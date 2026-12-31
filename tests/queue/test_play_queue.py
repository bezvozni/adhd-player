"""FIFO invariants and listening-paced planning, without accounts or models."""
import concurrent.futures
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import music
import player
import play_queue
import retention
import jev_mood
import codex_planner
from tests.paths import ROOT


class CommittedQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fifo-', dir=ROOT/'cache')
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(music, 'DB', str(Path(self.tmp.name)/'music.sqlite'))
        patcher.start(); self.addCleanup(patcher.stop)
        self.con = music.db(); self.addCleanup(self.con.close)
        player._tables(self.con)
        player.local_audio.table(self.con)
        self.tracks = [dict(videoId='sc:'+str(i), title=str(i), artists='Fixture', audio_url='/audio/'+str(i))
                       for i in range(30)]
        self.now = 1800000000

    def commit(self, tracks, target):
        play_queue.append(self.con, tracks, target)
        self.con.commit()
        return play_queue.snapshot(self.con)

    def hear(self, seconds, offset=0, kind='early'):
        self.con.execute("insert into plays(videoId,outcome,dwell_s,heard_s,at) values('heard',?,?,?,datetime(?,'unixepoch'))",
                         (kind, seconds, seconds, self.now-offset))
        self.con.commit()

    def test_append_and_smaller_target_preserve_every_existing_entry(self):
        original = self.commit(self.tracks[:5], 5)
        self.assertEqual(self.commit(list(reversed(self.tracks)), 2), original)
        larger = self.commit(list(reversed(self.tracks)), 8)
        self.assertEqual(larger[:5], original)
        self.assertEqual(len(larger), 8)

    def test_busy_selector_serves_existing_playable_commitments_without_writes(self):
        root = Path(self.tmp.name)
        storage = root / 'cache' / 'audio'
        storage.mkdir(parents=True)
        current, rejected, missing, truncated, first, second = self.tracks[:6]
        first = dict(first, bet_components={'experience': .7}, sources=[{'title': 'My playlist'}])
        ordered = self.commit([current, rejected, missing, truncated, first, second], 6)
        play_queue.policy(self.con)
        self.con.execute('insert into disliked(videoId,title) values(?,?)', (rejected['videoId'], rejected['title']))
        for index, track in enumerate(ordered):
            file = storage / (str(index) + '.m4a')
            if track['videoId'] != missing['videoId']:
                file.write_bytes(b'x' * (5 if track['videoId'] == truncated['videoId'] else 1024))
            self.con.execute('insert into local_audio(videoId,state,path) values(?,?,?)',
                             (track['videoId'], 'ready', str(file)))
        self.con.commit()
        with patch.object(music, 'HERE', str(root)), patch.object(
            music, '_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set())
        ), patch.object(music, 'db', side_effect=AssertionError('write path')):
            self.con.execute('begin immediate')
            try:
                with concurrent.futures.ThreadPoolExecutor(1) as executor:
                    with player._selection_lock, music._lock:
                        result = executor.submit(player.next_tracks, current=current['videoId'], view=True, explore=True).result(2)
            finally:
                self.con.rollback()
        self.assertEqual([t['queue_id'] for t in result['tracks'] + result['exploration']],
                         [ordered[4]['queue_id'], ordered[5]['queue_id']])
        head = result['tracks'][0]
        self.assertEqual(head['audio_url'], '/api/audio?v=sc%3A4')
        self.assertEqual(head['bet_components'], first['bet_components'])
        self.assertEqual(head['sources'], first['sources'])
        self.assertTrue(result['single_next'])
        self.assertEqual(result['selection_depth'], 1)
        self.assertEqual(play_queue.snapshot(self.con), ordered)

    def test_startup_uses_committed_audio_while_a_writer_is_active(self):
        root = Path(self.tmp.name)
        storage = root / 'cache' / 'audio'
        storage.mkdir(parents=True)
        ordered = self.commit(self.tracks[:2], 2)
        play_queue.policy(self.con)
        for index, track in enumerate(ordered):
            path = storage / (str(index) + '.m4a')
            path.write_bytes(b'x' * 1024)
            self.con.execute('insert into local_audio(videoId,state,path) values(?,?,?)',
                             (track['videoId'], 'ready', str(path)))
        self.con.commit()
        self.con.execute('begin immediate')
        try:
            with patch.object(music, 'HERE', str(root)), patch.object(
                music, '_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set())
            ), patch.object(
                music, 'db', side_effect=AssertionError('startup entered the writing selector')
            ):
                result = player.next_tracks(view=True, explore=True)
        finally:
            self.con.rollback()
        self.assertEqual([t['queue_id'] for t in result['tracks'] + result['exploration']],
                         [t['queue_id'] for t in ordered])
        self.assertEqual(play_queue.snapshot(self.con), ordered)

    def test_jev_mood_changes_the_first_bet_after_real_feedback(self):
        first, second, heard = self.tracks[:3]
        jev_mood.ensure(self.con)
        self.con.executemany("insert into jev_mood(videoId,recipe,status,mood,confidence,input_tokens,updated) values(?,?,'ready',?,.95,500,1)",
                             [(t['videoId'], jev_mood.RECIPE, mood) for t, mood in
                              ((first, 'dark'), (second, 'bright'), (heard, 'bright'))])
        self.assertEqual(retention.pick(self.con, [first, second], 1, sampling=False)[0]['videoId'], first['videoId'])
        self.con.execute("insert into plays(videoId,outcome,reward,at) values(?,'end',1,datetime('now'))",
                         (heard['videoId'],))
        pick = retention.pick(self.con, [first, second], 1, sampling=False)[0]
        self.assertEqual(pick['videoId'], second['videoId'])
        self.assertEqual(pick['bet_mood'], 'bright')
        self.assertGreater(pick['bet_contributions']['jev'], 0)
        self.con.execute('update plays set reward=-1')
        self.assertEqual(retention.pick(self.con, [first, second], 1, sampling=False)[0]['videoId'], first['videoId'])
        self.con.execute("update jev_mood set mood='unknown', energy='high', energy_confidence=.99 where videoId in (?,?)",
                         (second['videoId'], heard['videoId']))
        self.con.execute('update plays set reward=1')
        pick = retention.pick(self.con, [first, second], 1, sampling=False)[0]
        self.assertEqual((pick['videoId'], pick['bet_mood']), (second['videoId'], 'energy_high'))

    def test_jev_retains_unknown_request_without_charging_for_it_twice(self):
        import catalog
        import intro
        catalog.ensure(self.con)
        intro.ensure(self.con)
        jev_mood.ensure(self.con)
        track = ('sp:test', 'Fixture', 'Fixture artist')
        with patch.object(jev_mood, 'classify', side_effect=TimeoutError) as request:
            self.assertEqual(jev_mood.run_batch(self.con, 'test', [track], request)[2], 'TimeoutError')
            self.assertEqual(jev_mood.run_batch(self.con, 'test', [track], request), (0, 0, '', 0))
            request.assert_called_once()
        self.assertEqual(self.con.execute('select status from jev_mood').fetchone(), ('pending',))

    def test_jev_usage_sums_completed_recipes_and_keeps_pending_separate(self):
        self.assertEqual(jev_mood.usage(self.con, self.now),
                         dict(input_tokens=0, last_minute_input_tokens=0, pending_requests=0))
        jev_mood.ensure(self.con)
        self.con.executemany("""insert into jev_mood(videoId,recipe,status,input_tokens,updated)
                                values(?,?,?,?,?)""", [
            ('same', 'older-version', 'ready', 1_000, self.now-61),
            ('same', jev_mood.RECIPE, 'ready', 1_500, self.now-42),
            ('same', jev_mood.AUDIO_RECIPE, 'ready', 2_500, self.now-1),
            ('unknown', jev_mood.RECIPE, 'pending', None, self.now-5),
        ])
        self.assertEqual(jev_mood.usage(self.con, self.now),
                         dict(input_tokens=5_000, last_minute_input_tokens=4_000, pending_requests=1))
        self.assertEqual(jev_mood.usage(self.con, self.now+62)['last_minute_input_tokens'], 0)

    def test_codex_plan_is_applied_once_to_jev_work_without_leaking_track_names(self):
        rows = [(t['videoId'], t['title'], t['artists']) for t in self.tracks[:4]]
        workload = dict(llm_examples=3, manual_switches_per_minute=0)
        with patch.object(codex_planner, '_cli', return_value='codex'), \
             patch.object(codex_planner.intro, 'mood_evidence', return_value={'level': .2}), \
             patch.object(codex_planner, '_plan', return_value=([2, 0, 1], (5000, 4000, 30))) as plan:
            expected = [rows[i] for i in (2, 0, 1, 3)]
            self.assertEqual(codex_planner.plan_batch(self.con, rows, workload), expected)
            self.assertEqual(codex_planner.plan_batch(self.con, rows, workload), expected)
            plan.assert_called_once_with('codex', [
                dict(id=i, platform='soundcloud', has_acoustics=True) for i in range(3)])
            self.assertEqual(codex_planner.plan_batch(self.con, rows[1:], workload), rows[1:])
        totals = codex_planner.usage(self.con)
        self.assertEqual([totals[key] for key in ('runs','input_tokens','cached_input_tokens','output_tokens')],
                         [1, 5000, 4000, 30])

    def test_codex_cli_events_keep_usage_when_order_cannot_be_applied(self):
        lines = ('{"type":"item.completed","item":{"type":"agent_message","text":"{\\"order\\":[0,0]}"}}\n'
                 '{"type":"turn.completed","usage":{"input_tokens":15,"output_tokens":3}}')
        self.assertEqual(codex_planner._turn(lines, 2), (None, (15, None, 3)))
        limits = codex_planner._limits({'rateLimitsByLimitId': {'codex': {'primary': {
            'usedPercent': 14, 'windowDurationMins': 10080, 'resetsAt': self.now},
            'credits': {'balance':'0', 'unlimited':False}}}})
        self.assertEqual(limits['windows'], [dict(remaining_percent=86, window_minutes=10080, resets_at=self.now)])
        self.assertEqual(limits['credit_balance'], '0')

    def test_codex_quota_is_read_only_when_usage_asks_and_the_last_read_is_a_minute_old(self):
        class Asleep(Exception):
            pass

        class Refresh:   # stands in for QUOTA_REFRESH: waiting with nothing asked is where the monitor sleeps
            asked = False
            def set(self): self.asked = True
            def clear(self): self.asked = False
            def wait(self, timeout=None):
                if timeout is not None:
                    raise AssertionError('the quota monitor must not wake up on a timer')
                if not self.asked:
                    raise Asleep
                return True

        def monitor():   # the worker's quota thread, until it waits with nobody asking
            with self.assertRaises(Asleep):
                codex_planner.monitor_quota()

        def later(seconds):
            codex_planner._quota_read -= seconds

        reads = []
        quota = dict(windows=[], credit_balance=None, unlimited_credits=False)
        rows = [(t['videoId'], t['title'], t['artists']) for t in self.tracks[:3]]
        with patch.object(codex_planner, 'QUOTA_REFRESH', Refresh()), \
             patch.object(codex_planner, '_quota', None), patch.object(codex_planner, '_quota_read', None), \
             patch.object(codex_planner, '_cli', return_value='codex'), \
             patch.object(codex_planner, 'read_quota', side_effect=lambda command: reads.append(command) or quota):
            monitor()
            self.assertEqual(reads, [])   # no page asks: no codex app-server starts
            self.assertIsNone(codex_planner.usage(self.con)['quota'])
            monitor()
            self.assertEqual(reads, ['codex'])
            self.assertEqual(codex_planner.usage(self.con)['quota'], quota)
            monitor()
            later(59)
            codex_planner.usage(self.con)
            monitor()
            self.assertEqual(len(reads), 1)   # a read under a minute old is kept
            later(1)
            codex_planner.usage(self.con)
            monitor()
            self.assertEqual(len(reads), 2)
            with patch.object(codex_planner.intro, 'mood_evidence', return_value=None), \
                 patch.object(codex_planner, '_plan', return_value=([1, 0], (10, 0, 2))):
                codex_planner.plan_batch(self.con, rows, dict(llm_examples=2, manual_switches_per_minute=0))
            monitor()
            self.assertEqual(len(reads), 2)   # a plan alone starts no app-server
            codex_planner.usage(self.con)
            monitor()
            self.assertEqual(len(reads), 3)   # but the next request reads the quota it spent at once

    def test_codex_usage_survives_a_plan_marking_the_quota_stale_during_its_check(self):
        class Clock:   # plan_batch on the Jev thread marks the quota stale between usage()'s two looks at it
            def monotonic(self):
                codex_planner._quota_read = None
                return 1000.0

        with patch.object(codex_planner, 'QUOTA_REFRESH') as refresh, \
             patch.object(codex_planner, '_quota_read', 0.0), patch.object(codex_planner, 'time', Clock()):
            codex_planner.usage(self.con)
        refresh.set.assert_called_once_with()

    def test_only_actual_start_or_explicit_failure_consumes_matching_occurrence(self):
        first = self.commit(self.tracks[:2], 2)[0]
        for kind in ('early', 'end', 'like'):
            self.assertFalse(play_queue.consume(self.con, dict(first, kind=kind)))
        self.assertFalse(play_queue.consume(self.con, dict(first, kind='start', queue_id=999)))
        self.assertFalse(play_queue.consume(self.con, dict(videoId=first['videoId'], kind='start')))
        self.assertTrue(play_queue.consume(self.con, dict(first, kind='start')))
        replay = self.commit([first], 2)[-1]
        self.assertGreater(replay['queue_id'], first['queue_id'])
        self.assertFalse(play_queue.consume(self.con, dict(first, kind='start')))
        self.assertTrue(play_queue.consume(self.con, dict(replay, kind='unplayable:file')))

    def test_fifo_survives_connection_restart(self):
        original = self.commit(self.tracks[:5], 5)
        other = music.db()
        try:
            self.assertEqual(play_queue.snapshot(other), original)
        finally:
            other.close()

    def test_fast_changes_grow_buffer_and_long_hold_deepens_selection(self):
        play_queue.policy(self.con, self.now)
        for i in range(8):
            self.hear(3, offset=7-i)
            play_queue.note_transition(self.con, dict(kind='early', manual_switch=True, queue_id=i+1), self.now)
        fast = play_queue.policy(self.con, self.now)
        self.assertEqual(fast['queue_target'], 10)
        self.con.execute("insert into served values('current',datetime(?,'unixepoch'))", (self.now-180,))
        slow = play_queue.policy(self.con, self.now+180)
        self.assertEqual(slow['queue_target'], 10)
        self.assertGreater(slow['candidate_budget'], fast['candidate_budget'])
        self.assertLess(slow['exploration'], fast['exploration'])

    def test_dwell_not_seek_cursor_sets_cadence(self):
        self.hear(2)
        self.con.execute('update plays set heard_s=230')
        self.assertEqual(play_queue.policy(self.con, self.now)['cadence_seconds'], 2)

    def test_manual_skips_increase_background_work_and_age_out(self):
        idle = play_queue.discovery_workload(self.con, self.now)
        play_queue.note_transition(self.con, dict(kind='end', queue_id=99), self.now)
        cancelled = dict(kind='early', manual_switch=False, queue_id=98)
        play_queue.note_transition(self.con, cancelled, self.now)
        self.assertEqual(play_queue.discovery_workload(self.con, self.now), idle)

        for queue_id in range(4):
            event = dict(kind='early', manual_switch=True, queue_id=queue_id, dwell=4)
            play_queue.note_transition(self.con, event, self.now)
            play_queue.note_transition(self.con, event, self.now)
        burst = play_queue.discovery_workload(self.con, self.now)
        self.assertEqual(burst['manual_switches_per_minute'], 4)
        for field in ('jev_tracks', 'llm_examples', 'local_fingerprints'):
            self.assertGreater(burst[field], idle[field])
        self.assertEqual(play_queue.discovery_workload(self.con, self.now + 60), idle)

    def test_trust_scales_with_listening_and_ready_audio(self):
        def profile(at, prepared=12):
            return play_queue.trust_profile(self.con, at, 12, prepared, 40_000)

        def finish(queue_id, dwell, kind):
            at = self.now + queue_id
            play_queue.note_transition(self.con, dict(kind=kind, manual_switch=kind != 'end',
                                                      queue_id=queue_id, dwell=dwell), at)
            self.con.execute("""insert into plays(videoId,outcome,dwell_s,length_s,queue_id,bet_score,reward)
                             values(?,?,?,?,?,1,?)""",
                             ('sc:fixture', 'done' if kind == 'end' else 'early', dwell, 120, queue_id,
                              1 if kind == 'end' else -.8))
            return profile(at)

        self.assertEqual(profile(self.now)['selection_trust'], 0)
        self.assertEqual(profile(self.now)['selection_depth'], 1)
        holds = [finish(i, 120, 'end') for i in range(1, 9)]
        self.assertEqual([x['selection_depth'] for x in holds[:4]], [1]*4)
        self.assertEqual(holds[-1]['selection_trust'], 100)
        self.assertEqual(holds[-1]['selection_depth'], 12)
        self.assertEqual(profile(self.now + 8, prepared=0)['selection_trust'], 60)
        self.assertEqual(profile(self.now + 8, prepared=0)['selection_depth'], 1)
        drops = [finish(9, 4, 'early'), finish(10, 5, 'alt_x')]
        self.assertGreater(holds[-1]['selection_trust'], drops[0]['selection_trust'])
        self.assertGreater(drops[0]['selection_trust'], drops[1]['selection_trust'])
        self.assertGreater(drops[1]['selection_trust'], 0)
        self.assertLess(drops[1]['selection_depth'], drops[0]['selection_depth'])
        idle = profile(self.now + 1810)
        self.assertGreater(idle['selection_trust'], 0)
        self.assertLess(idle['selection_trust'], drops[1]['selection_trust'])
        self.assertEqual(idle['selection_depth'], 1)

    def test_trust_uses_catalog_listened_fraction_and_forecast_accuracy(self):
        for queue_id in range(1, 9):
            play_queue.note_transition(self.con, dict(kind='early', manual_switch=True,
                                                      queue_id=queue_id, dwell=30), self.now)
            self.con.execute("""insert into plays(videoId,outcome,dwell_s,heard_s,length_s,queue_id,bet_score,reward)
                              values('sc:fixture','early',30,120,120,?,.4,-.4)""", (queue_id,))

        def profile(size):
            return play_queue.trust_profile(self.con, self.now, 12, 12, size)

        baseline = profile(400)
        self.assertEqual(baseline['selection_metrics'], {
            'catalog_size': 400, 'listen_count': 8, 'listened_percent': 25.0,
            'bet_count': 8, 'bet_accuracy_percent': 60.0})
        larger_catalog = profile(1200)
        self.assertGreater(larger_catalog['selection_trust'], baseline['selection_trust'])
        self.con.execute('update plays set bet_score=reward')
        better_bets = profile(1200)
        self.assertEqual(better_bets['selection_metrics']['bet_accuracy_percent'], 100)
        self.assertGreater(better_bets['selection_trust'], larger_catalog['selection_trust'])
        self.con.execute('update plays set dwell_s=60')
        longer_listening = profile(1200)
        self.assertEqual(longer_listening['selection_metrics']['listened_percent'], 50)
        self.assertGreater(longer_listening['selection_trust'], better_bets['selection_trust'])
        self.con.execute('update plays set bet_score=null')
        self.assertIsNone(profile(1200)['selection_metrics']['bet_accuracy_percent'])

    def test_selection_reads_recent_history_without_scanning_it(self):
        """Selection runs under the main lock: it reaches the latest skips and ends through the index on `at` and
        converts only the latest start time, with the same results as a full scan (issue #189)."""
        for queue_id in range(1, 61):
            at = self.now - 2 * ((60 - queue_id) // 2)   # pairs share a time; the play id orders such ties
            kind = 'end' if queue_id % 3 else 'early'
            self.con.execute('insert into queue_transitions(token,kind,at,dwell_s) values(?,?,?,?)',
                             ('q:' + str(queue_id), kind, at, queue_id % 7))
            self.con.execute("""insert into plays(videoId,outcome,dwell_s,length_s,queue_id,bet_score,reward)
                             values('sc:fixture',?,?,120,?,.5,?)""",
                             ('done' if kind == 'end' else 'early', 10 * (queue_id % 12), queue_id,
                              1 if kind == 'end' else -.5))
        for i in range(50):   # inserted out of order; the latest start was 100 s ago
            self.con.execute("insert into served values(?,datetime(?,'unixepoch'))",
                             ('served' + str(i), self.now - 100 - 10 * ((37 * i + 11) % 50)))
        play_queue.policy(self.con, self.now)   # writes the policy row
        self.con.commit()
        reader = music.db(); self.addCleanup(reader.close)
        converted = []

        def strftime(fmt, value):   # a connection may replace a built-in SQL function; this one counts its calls
            converted.append(value)
            return value and str(int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()))

        reader.create_function('strftime', 2, strftime)   # before the reader prepares any statement that uses it

        class Recorder:
            def __init__(self, con):
                self.con, self.queries = con, []

            def execute(self, sql, params=()):
                self.queries.append((sql, params))
                return self.con.execute(sql, params)

        def read():
            recorder = Recorder(reader)
            results = (play_queue.trust_profile(recorder, self.now, 12, 12, 400),
                       play_queue.read_policy(recorder, self.now), play_queue.discovery_workload(recorder, self.now))
            return results, recorder.queries

        indexed, queries = read()
        self.assertEqual(len(converted), 1)   # the latest start only, not each of the 50
        self.assertEqual(indexed[1]['cadence_seconds'], 100)
        self.assertEqual(indexed[0]['selection_metrics']['listen_count'], 24)   # the 24 latest transitions
        history = [(sql, params) for sql, params in queries
                   if 'queue_transitions' in sql and sql.lstrip().lower().startswith('select')]
        self.assertEqual(len(history), 3)   # trust_profile, read_policy and discovery_workload
        for sql, params in history:
            plan = [row[3] for row in reader.execute('explain query plan ' + sql, params)]
            self.assertTrue(any('USING INDEX queue_transitions_at' in step for step in plan), plan)
            self.assertFalse([step for step in plan if step.startswith('SCAN') or step == 'USE TEMP B-TREE FOR ORDER BY'],
                             plan)
        self.con.execute('drop index queue_transitions_at')
        self.assertEqual(read()[0], indexed)

    def test_acquaintance_gives_unexplored_styles_a_chance(self):
        self.con.execute("INSERT INTO arm(key,n,sum_r) VALUES('fam:techno', 100, 0)")
        known = dict(self.tracks[0], title='Techno', bet_prior=0)
        novel = dict(self.tracks[1], title='Synthwave', bet_prior=0)
        for trust, expected in [(1, known), (0, novel)]:
            ranked = retention.pick(self.con, [known.copy(), novel.copy()], 2, sampling=False, trust=trust)
            self.assertEqual(ranked[0]['videoId'], expected['videoId'])

    def test_full_queue_requests_do_not_invoke_recommender_or_downloader(self):
        self.commit(self.tracks[:2], 2)
        original = player.next_tracks(24)
        with patch.object(player.retention, 'pick', side_effect=AssertionError('reranked unchanged queue')), \
             patch.object(player.local_audio, 'prepare', side_effect=AssertionError('unneeded download')):
            self.assertEqual(player.next_tracks(24), original)
            self.assertEqual(player.next_tracks(24), original)

    def test_audio_metadata_refresh_preserves_persistent_fifo(self):
        original=self.commit(self.tracks[:2],2)
        with patch.object(player.local_audio,'ready_tracks',side_effect=lambda c,t:[dict(x,audio_platform='soundcloud',source_url='https://soundcloud.com/fixture/track') for x in t]):
            result=player.next_tracks()
        self.assertEqual([t['queue_id'] for t in result],[t['queue_id'] for t in original])
        self.assertTrue(all(t['audio_platform']=='soundcloud' for t in result))
        stored = play_queue.snapshot(self.con)
        self.assertEqual([(t['queue_id'],t['videoId'],t['audio_url']) for t in stored],
                         [(t['queue_id'],t['videoId'],t['audio_url']) for t in original])

    def test_all_committed_members_receive_current_typed_sources(self):
        original=self.commit(self.tracks[:2],2)
        self.con.execute('insert into tracks(videoId,title,artists) values(?,?,?)',
                         (self.tracks[0]['videoId'],self.tracks[0]['title'],self.tracks[0]['artists']))
        sid=player.source_graph.register(self.con,'youtube','radio','seed','Личное радио')
        player.source_graph.link(self.con,self.tracks[0]['videoId'],sid);self.con.commit()
        result=player.next_tracks()
        self.assertEqual({t['queue_id'] for t in result},{t['queue_id'] for t in original})
        sourced=next(t for t in result if t['videoId']==self.tracks[0]['videoId'])
        self.assertEqual([(x['platform'],x['kind'],x['title']) for x in sourced['sources']],
                         [('youtube','radio','Личное радио')])
        self.assertNotIn('sources',play_queue.snapshot(self.con)[0])

    def test_concurrent_refills_append_once_and_return_same_fifo(self):
        def rank(c, tracks, n, **kwargs):
            return tracks[:n]
        with patch.object(music, 'pool_ready', return_value=self.tracks), \
             patch.object(player.retention, 'pick', side_effect=rank), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c,t:t):
            with concurrent.futures.ThreadPoolExecutor(4) as workers:
                results = list(workers.map(lambda _:player.next_tracks(24), range(4)))
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(len(results[0]), 1)
        self.assertEqual(len({t['queue_id'] for t in results[0]}), 1)

    def test_discovery_admits_the_response_to_the_current_tracks_skip(self):
        original = self.commit(self.tracks[:1], 1)[0]
        self.con.execute('insert into tracks(videoId,title,artists) values(?,?,?)',
                         (original['videoId'], 'Techno', 'Fixture'))
        self.con.commit()
        self.assertTrue(play_queue.consume(self.con, dict(original, kind='start')))
        self.con.commit()
        candidates = [dict(self.tracks[1], title='Techno', bet_prior=0),
                      dict(self.tracks[2], title='Synthwave', bet_prior=0)]
        plain_pick = retention.pick
        with patch.dict('os.environ', {'MUSIC_SELECTION_MODE': 'full'}), \
             patch.object(music, 'pool_ready', return_value=candidates), \
             patch.object(player.local_audio, 'prepare') as prepare, \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(retention.random, 'gauss', side_effect=lambda mean, deviation: mean), \
             patch.object(retention, 'pick', wraps=plain_pick) as pick:
            self.assertEqual(player.next_tracks(0), [])
            self.assertEqual(play_queue.snapshot(self.con), [])
            view = player.next_tracks(current=original['videoId'], view=True)
            self.assertEqual(view['selection_depth'], 1)
            extra = pick.call_args.kwargs['extra']
            self.assertEqual(extra[0]['videoId'], original['videoId'])
            self.assertLess(extra[1], 0)
            self.assertEqual(view['tracks'][0]['videoId'], candidates[0]['videoId'])
            self.assertLess(view['tracks'][0]['bet_components']['game'], 0)
            self.assertEqual(prepare.call_args.kwargs['reserve_target'], player.local_audio.READY_RESERVE)
            self.assertEqual(view['tracks'][0]['queue_id'], play_queue.snapshot(self.con)[0]['queue_id'])
        self.assertFalse(self.con.execute('select 1 from plays').fetchone())
        self.assertEqual(retention.session_mood.recent(self.con), [])

    def test_discovery_interleaves_platforms_and_origins_before_limiting_candidates(self):
        tracks = [dict(platform=platform, source=source, videoId=i) for i, (platform, source) in enumerate([
            ('soundcloud','search'), ('soundcloud','search'), ('soundcloud','radio'),
            ('youtube','home'), ('youtube','home'), ('spotify','playlist'), ('tiktok','foryou')])]
        self.assertEqual([t['videoId'] for t in player._discovery_order(tracks)], [0, 3, 5, 6, 2, 4, 1])

    def test_exploration_offers_ready_files_without_committing_a_head(self):
        parked = self.commit(self.tracks[:1], 1)
        self.con.executemany("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                             [(t['videoId'], t['title'], t['artists']) for t in self.tracks[:3]])
        self.con.commit()
        with patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(player.local_audio, 'finish'):
            view = player.next_tracks(view=True, explore=True)
            self.assertEqual(view['tracks'], [])
            self.assertEqual(view['selection_depth'], 1)
            self.assertTrue(view['single_next'])
            options = view['exploration']
            self.assertEqual({t['videoId'] for t in options}, {t['videoId'] for t in self.tracks[1:3]})
            self.assertTrue(all(t['queue_id'] < 0 and t['distances'] for t in options))
            self.assertFalse(self.con.execute('select 1 from exploratory_starts').fetchone())
            player.on_event(dict(options[0], kind='start'))
            player.on_event(dict(options[0], kind='start'))
        self.assertEqual(self.con.execute('select id,videoId from exploratory_starts').fetchall(),
                         [(options[0]['queue_id'], options[0]['videoId'])])
        self.assertEqual(play_queue.snapshot(self.con), parked)

    def test_trust_offers_one_pinned_head_and_keeps_previous_commitments(self):
        current, first, second, spare = self.tracks[:4]
        parked = self.commit([first, second], 2)
        self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,1)",
                         (spare['videoId'], spare['title'], spare['artists']))
        self.con.commit()
        profile = {'selection_trust':70, 'selection_depth':6, 'selection_metrics':{}}
        with patch.object(play_queue, 'trust_profile', return_value=profile), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda con, tracks: tracks), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(music, 'pool_ready', return_value=[spare]), \
             patch.object(retention, 'pick', side_effect=lambda con,t,n,**kw:t):
            args = dict(current=current['videoId'], view=True, explore=True)
            result = player.next_tracks(**args)
            self.assertTrue(result['single_next'])
            self.assertEqual(result['selection_depth'], 1)
            self.assertEqual([t['queue_id'] for t in result['tracks']], [parked[0]['queue_id']])
            self.assertEqual(player.next_tracks(**args)['tracks'], result['tracks'])
            self.assertEqual(play_queue.snapshot(self.con), parked)
            self.assertEqual(result['exploration'][0]['queue_id'], parked[1]['queue_id'])
            self.assertTrue(play_queue.consume(self.con, dict(parked[0], kind='start')))
            self.con.commit()
            self.assertEqual([t['queue_id'] for t in player.next_tracks(**args)['tracks']], [parked[1]['queue_id']])
            self.assertTrue(play_queue.consume(self.con, dict(parked[1], kind='start')))
            self.con.commit()
            view = player.next_tracks(**args)
            self.assertEqual(view['tracks'], [])
            self.assertEqual([t['videoId'] for t in view['exploration']], [spare['videoId']])
            self.assertFalse(view['exploration'][0]['exploratory'])
            self.assertEqual(play_queue.snapshot(self.con), [])

    def test_start_marks_track_served_before_refill_can_requeue_it(self):
        first = self.commit(self.tracks[:1], 1)[0]
        seen = []
        def interleaved_finish(con, event):
            seen.extend(player.next_tracks(24))
        with patch.object(music, 'pool_ready', return_value=self.tracks[:1]), \
             patch.object(player.local_audio, 'finish', side_effect=interleaved_finish), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c,t:t), \
             patch.object(player.local_audio, 'library_tracks', return_value=[]), \
             patch.object(player.retention, 'pick', side_effect=lambda c,t,n,**kw:t[:n]), \
             patch.object(player.feedback, 'submit'):
            player.on_event(dict(first, kind='start'))
        self.assertEqual(seen, [])
        self.assertEqual(play_queue.snapshot(self.con), [])

    def test_duplicate_start_acknowledgement_does_not_report_premature_listening(self):
        first = self.commit(self.tracks[:1], 1)[0]
        with patch.object(player.feedback, 'submit') as report:
            player.on_event(dict(first, kind='start'))
            player.on_event(dict(first, kind='start'))
        report.assert_not_called()

    def test_each_manual_switch_admits_two_after_consuming_one_without_cap(self):
        initial = play_queue.policy(self.con, self.now)['queue_target']
        for i in range(30):
            event = dict(kind='early', manual_switch=True, queue_id=i+1)
            self.assertEqual(play_queue.note_transition(self.con, event, self.now), 2)
            self.assertIsNone(play_queue.note_transition(self.con, event, self.now))
            self.assertEqual(play_queue.policy(self.con, self.now)['queue_target'], initial+i+1)
        for event in (dict(kind='early', queue_id=100), dict(kind='like', manual_switch=True, queue_id=101)):
            self.assertIsNone(play_queue.note_transition(self.con, event, self.now))

    def test_exact_manual_auto_auto_auto_manual_auto_admission_sequence(self):
        initial = self.commit(self.tracks[:5], 5)
        for i, (kind, expected, target, streak) in enumerate([
                ('early',2,6,0), ('end',0,5,1), ('end',1,5,2), ('end',1,5,3),
                ('early',2,6,0), ('end',0,5,1)]):
            event=dict(kind=kind,manual_switch=kind=='early',queue_id=100+i)
            self.assertEqual(play_queue.note_transition(self.con,event,self.now),expected)
            state=play_queue.policy(self.con,self.now)
            self.assertEqual((state['queue_target'],state['auto_streak']),(target,streak))
            self.assertIsNone(play_queue.note_transition(self.con,event,self.now))
        self.assertEqual(play_queue.snapshot(self.con), initial)


    def test_priority_changes_order_without_losing_occurrences(self):
        original = self.commit([dict(t, bet_score=b) for t,b in zip(self.tracks,[.1,.8,.2])],3)
        self.assertEqual([t['title'] for t in original], ['1','0','2'])
        key = play_queue.pricing_key(self.con)
        play_queue.reprice(self.con,[dict(t, bet_score=.9, bet_contributions={'game': .9})
                                     if t['title']=='0' else t for t in original],key)
        changed=play_queue.snapshot(self.con)
        self.assertEqual([t['title'] for t in changed],['0','2','1'])
        self.assertEqual(changed[0]['bet_contributions'],{'game': .9})
        self.assertEqual({t['queue_id'] for t in changed},{t['queue_id'] for t in original})
        self.assertEqual({t['audio_url'] for t in changed},{t['audio_url'] for t in original})
        self.con.commit()
        self.assertEqual(play_queue.snapshot(self.con),changed)

    def test_stake_sequence_persists_across_starts_and_connections(self):
        stakes = [.8, -.7, .6, -.5, .4, -.3]
        original = self.commit([dict(track, bet_score=stake) for track, stake in zip(self.tracks, stakes)], 6)
        self.assertEqual([track['bet_score'] for track in original], stakes)
        self.con.execute('alter table queue_policy drop column next_low')
        self.con.commit()
        self.assertEqual(play_queue.snapshot(self.con), original)
        for index, track in enumerate(original):
            self.assertFalse(play_queue.consume(self.con, dict(track, kind='early')))
            self.assertTrue(play_queue.consume(self.con, dict(track, kind='start')))
            self.assertFalse(play_queue.consume(self.con, dict(track, kind='start')))
            self.con.commit()
            reopened = music.db()
            try:
                self.assertEqual(play_queue.snapshot(reopened), original[index+1:])
            finally:
                reopened.close()

    def test_one_slot_refills_alternate_extremes_of_ready_tracks(self):
        stakes = [.8, -.7, .6, -.5, .4, -.3]
        candidates = [dict(track, bet_score=stake) for track, stake in zip(self.tracks, stakes)]
        with patch.object(music, 'pool_ready', return_value=candidates), \
             patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(player.local_audio, 'finish'), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda con, tracks: tracks):
            for stake in stakes:
                view = player.next_tracks(view=True)
                self.assertEqual(view['selection_depth'], 1)
                self.assertEqual([track['bet_score'] for track in view['tracks']], [stake])
                player.on_event(dict(view['tracks'][0], kind='start'))

    def test_equal_and_unknown_stakes_keep_their_queue_order(self):
        tracks = [dict(track, queue_id=i, bet_score=stake) for i, (track, stake) in
                  enumerate(zip(self.tracks, [None, .5, -.5, -.5, .5, None]))]
        order = play_queue.alternating_stakes(reversed(tracks), low_first=True)
        self.assertEqual([track['queue_id'] for track in order], [2, 1, 3, 4, 0, 5])

    def test_soundcloud_supplements_three_primary_tracks_at_a_time(self):
        stakes = [('sc:high', .95), ('sc:low', -.95), ('abcdefghijk', .7),
                  ('sp:next', .4), ('tt:123', -.2), ('bcdefghijkl', .2)]
        candidates = [dict(videoId=vid, title=vid, artists='Fixture', bet_score=score)
                      for vid, score in stakes]
        expected = ['abcdefghijk', 'tt:123', 'sp:next', 'sc:low', 'bcdefghijkl', 'sc:high']
        with patch.object(music, 'pool_ready', return_value=candidates), \
             patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(player.local_audio, 'finish'), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda con, tracks: tracks):
            for vid in expected:
                [choice] = player.next_tracks()
                self.assertEqual(choice['videoId'], vid)
                player.on_event(dict(choice, kind='start'))

    def test_retained_fallback_keeps_soundcloud_supplemental_and_excludes_playing_track(self):
        retained = [dict(videoId=vid, title=vid, artists='Fixture', from_library=True)
                    for vid in ('sc:old', 'sc:new', 'abcdefghijk')]
        with patch.object(music, 'pool_ready', return_value=[]), \
             patch.object(player.local_audio, 'prepare'), \
             patch.object(player.local_audio, 'ready_tracks', return_value=[]), \
             patch.object(player.local_audio, 'library_tracks', return_value=retained) as library:
            [choice] = player.next_tracks(current='zyxwvutsrqp')
        library.assert_called_once_with(unittest.mock.ANY, n=None, exclude={'zyxwvutsrqp'})
        self.assertEqual(choice['videoId'], 'abcdefghijk')

    def test_idle_preparation_expands_new_audio_without_changing_committed_queue(self):
        committed = self.commit(self.tracks[:1], 1)
        status = {'available': 9, 'draft_available': 9, 'primary_available': 7,
                  'primary_draft_available': 7, 'primary_pending': False}
        candidates = [dict(self.tracks[1], videoId='sp:new', bet_score=.5)]
        with patch.object(music, 'preparation_allowed', return_value=True), patch.object(music, 'pool_ready', return_value=candidates), patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), patch.object(player.local_audio, 'status', return_value=status), patch.object(player.local_audio, 'prepare') as prepare:
            player.next_tracks(0)
        prepare.assert_called_once()
        self.assertEqual(prepare.call_args.kwargs['reserve_target'], player.local_audio.READY_RESERVE)
        self.assertEqual(play_queue.snapshot(self.con), committed)

    def test_library_does_not_satisfy_battle_new_audio_target(self):
        status = {'available': 120, 'draft_available': 2, 'primary_available': 118,
                  'primary_draft_available': 2, 'primary_pending': False}
        candidates = [dict(self.tracks[1], videoId='sp:new', bet_score=.5)]
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'pool_ready', return_value=candidates), patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), patch.object(player.local_audio, 'status', return_value=status), patch.object(player.local_audio, 'prepare') as prepare:
            player.next_tracks(0)
        prepare.assert_called_once()
        self.assertEqual(prepare.call_args.kwargs['reserve_target'], 8)
        self.assertEqual(play_queue.snapshot(self.con), [])

    def test_full_idle_draft_reserve_does_not_start_more_downloads(self):
        status = {'available': 138, 'draft_available': 24, 'primary_available': 30,
                  'primary_draft_available': 7, 'primary_pending': False}
        with patch.object(music, 'preparation_allowed', return_value=True), patch.object(player.local_audio, 'status', return_value=status), patch.object(player.local_audio, 'prepare') as prepare:
            player.next_tracks(0)
        prepare.assert_not_called()

    def test_idle_full_soundcloud_reserve_leaves_room_for_primary_audio(self):
        committed = self.commit(self.tracks[:1], 1)
        candidates = [dict(self.tracks[1], bet_score=.8),
                      dict(self.tracks[2], videoId='sp:main', bet_score=.4)]
        status = {'available': 24, 'draft_available': 24, 'primary_available': 0,
                  'primary_draft_available': 0, 'primary_pending': False}
        with patch.object(music, 'pool_ready', return_value=candidates), \
             patch.object(player.retention, 'pick', side_effect=lambda con, tracks, n, **kw: tracks[:n]), \
             patch.object(player.local_audio, 'status', return_value=status), \
             patch.object(player.local_audio, 'prepare') as prepare:
            player.next_tracks(0)
            self.assertEqual([t['videoId'] for t in prepare.call_args.args[1]], ['sp:main'])
            self.assertEqual(prepare.call_args.kwargs['reserve_target'], 25)
            self.assertEqual(prepare.call_args.kwargs['preserve_ids'], {committed[0]['videoId']})
            self.assertFalse(prepare.call_args.kwargs['prune'])
            self.assertEqual(play_queue.snapshot(self.con), committed)

    def test_raw_stakes_are_stable_without_random_resampling(self):
        with patch.object(retention.random,'gauss',side_effect=AssertionError('random stake')):
            first=retention.pick(self.con,[dict(t) for t in self.tracks[:3]],3,sampling=False)
            second=retention.pick(self.con,[dict(t) for t in reversed(first)],3,sampling=False)
        self.assertEqual([(t['videoId'],t['bet_score']) for t in first],
                         [(t['videoId'],t['bet_score']) for t in second])
        self.assertTrue(all('bet_components' in t for t in first))
        for track in first:
            self.assertAlmostEqual(sum(track['bet_contributions'].values()),track['bet_score'],places=5)

    def test_personal_library_guides_bets_without_creating_plays(self):
        graph = player.source_graph
        library = graph.register(self.con,'spotify','saved','account:saved','Personal saved tracks')
        discovery = graph.register(self.con,'soundcloud','playlist','public:search','Suggested playlist')
        for vid, artist, source in [('sp:saved','Saved Artist',library), ('sc:public','Public Artist',discovery)]:
            self.con.execute('insert into tracks(videoId,title,artists) values(?,?,?)',(vid,'Song',artist))
            graph.link(self.con,vid,source)
        candidates = [dict(videoId='sc:new',title='Song',artists='Public Artist',bet_prior=0),
                      dict(videoId='sp:new',title='Song',artists='Saved Artist',bet_prior=0),
                      dict(videoId='sp:saved',title='Song',artists='Saved Artist',bet_prior=0)]
        ranked = retention.pick(self.con,candidates,3,sampling=False)
        self.assertEqual([t['videoId'] for t in ranked],['sp:saved','sp:new','sc:new'])
        self.assertIn('account',ranked[0]['bet_components'])
        self.assertNotIn('account',ranked[-1]['bet_components'])
        self.assertEqual([t['bet_contributions']['account'] for t in ranked],[.068,.034,0])
        self.assertEqual(self.con.execute('select count(*) from plays').fetchone()[0],0)

    def test_three_fast_manual_skips_allow_detected_start_until_long_hold(self):
        for i in range(3):
            play_queue.note_transition(self.con,dict(kind='early',manual_switch=True,queue_id=i,dwell=3),self.now+i)
            self.assertEqual(play_queue.policy(self.con,self.now+i)['rapid_skipping'],i==2)
        rapid = play_queue.policy(self.con,self.now+3)['rapid_skipping']
        self.assertEqual(player._start_fraction({'start_moment':23,'duration_s':100},rapid), .23)
        self.assertEqual(player._start_fraction({'duration_s':100},rapid), 0)
        self.assertEqual(player._start_fraction({'start_moment':93,'duration_s':100},rapid), 0)
        self.con.execute("insert into served values('held',datetime(?,'unixepoch'))",(self.now,))
        self.assertFalse(play_queue.policy(self.con,self.now+31)['rapid_skipping'])
        self.assertFalse(play_queue.policy(self.con,self.now+50)['rapid_skipping'])

    def test_cancelled_or_duplicate_gestures_do_not_trigger_rapid_mode(self):
        event=dict(kind='early',manual_switch=True,queue_id=1,dwell=2)
        for i in range(5):
            play_queue.note_transition(self.con,event,self.now+i)
            play_queue.note_transition(self.con,dict(kind='early',queue_id=i+10,dwell=2),self.now+i)
        self.assertFalse(play_queue.policy(self.con,self.now+5)['rapid_skipping'])
        self.assertEqual(play_queue.policy(self.con,self.now+5)['discovery_reserve'], 4)

    def test_burst_expands_only_after_repeated_quick_skips_and_releases_on_hold(self):
        for i, target in enumerate((4, 4, 8, 8, 12)):
            play_queue.note_transition(self.con,
                dict(kind='early', manual_switch=True, queue_id=i, dwell=.4), self.now+i)
            self.assertEqual(play_queue.policy(self.con, self.now+i)['discovery_reserve'], target)
        self.assertEqual(play_queue.policy(self.con, self.now+17)['discovery_reserve'], 4)
        play_queue.note_transition(self.con,
            dict(kind='early', manual_switch=True, queue_id=90, dwell=3), self.now+5)
        self.assertEqual(play_queue.policy(self.con, self.now+5)['discovery_reserve'], 4)

    def test_burst_view_varies_ready_files_without_consuming_commitments(self):
        parked = self.commit(self.tracks[:1], 1)
        candidates = [dict(videoId=v, title=v, artists='Artist') for v in
                      ['sc:'+str(i+30) if i%2 else 'sp:'+str(i+30) for i in range(16)]]
        self.con.executemany("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             [(t['videoId'], t['title'], t['artists'], i) for i,t in enumerate(candidates)])
        for i in range(5):
            play_queue.note_transition(self.con, dict(kind='early',manual_switch=True,queue_id=100+i,dwell=.5),self.now+i)
        self.con.commit()
        with patch.object(player.time,'time',return_value=self.now+5), \
             patch.object(play_queue,'trust_profile',return_value={'selection_trust':70,'selection_metrics':{}}), \
             patch.object(player.local_audio,'ready_tracks',side_effect=lambda c,tracks:tracks), \
             patch.object(player.retention,'pick',side_effect=lambda c,t,n,**kw:t):
            kwargs = dict(view=True,explore=True)
            burst = player.next_tracks(current='first', **kwargs)
            other = player.next_tracks(current='second', **kwargs)
            settled = player.next_tracks(current='first',settled=True, **kwargs)
        self.assertEqual(burst['selection_depth'], 1)
        self.assertEqual(burst['tracks'], [])
        self.assertEqual(len(burst['exploration']), 12)
        self.assertEqual({t['videoId'].split(':')[0] for t in burst['exploration']}, {'sp','sc'})
        self.assertNotEqual([t['videoId'] for t in burst['exploration']], [t['videoId'] for t in other['exploration']])
        self.assertEqual(settled['skip_burst'], 0)
        self.assertEqual(len(settled['exploration']), 4)
        self.assertEqual(settled['tracks'][0]['queue_id'], parked[0]['queue_id'])
        self.assertEqual(play_queue.snapshot(self.con), parked)



    def test_play_history_keeps_forecast_at_airing_time(self):
        first=self.commit([dict(self.tracks[0],bet_score=.42)],1)[0]
        with patch.object(player.local_audio,'finish'),patch.object(player.feedback,'submit'):
            player.on_event(dict(first,kind='early',dwell=4,pos=4,dur=100))
        row=self.con.execute('select queue_id,bet_score,reward from plays order by id desc limit 1').fetchone()
        self.assertEqual(row[:2],(first['queue_id'],.42))
        history=player._collect_stats()['bet_history']   # player.stats() itself answers before the numbers exist
        self.assertEqual(history[-1]['bet_score'],.42)
        self.assertLess(history[-1]['reward'],0)

    def test_exploration_scores_across_library_instead_of_looping_newest_playlist(self):
        # M63: a freshly archived cluster at the top of local_audio.updated DESC
        # must not fill exploration when better-scoring tracks exist across the library.
        bad_src = player.source_graph.register(self.con, 'youtube', 'playlist', 'PL_BAD', 'Her Lies')
        good_ids = []
        for i in range(10):
            vid = f'goodVid00{i:02d}'
            good_ids.append(vid)
            sid = player.source_graph.register(self.con, 'youtube', 'mix', f'MX_{i}', f'Mix {i}')
            self.con.execute("insert or replace into tracks(videoId,title,artists) values(?,?,?)",
                             (vid, f'Good Track {i}', f'Good Artist {i}'))
            self.con.execute("insert or replace into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')",
                             (vid, f'Good Track {i}', f'Good Artist {i}'))
            player.source_graph.link(self.con, vid, sid)
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, f'Good Track {i}', f'Good Artist {i}', 10 + i))
        for i in range(40):
            vid = f'banaVid00{i:02d}'
            self.con.execute("insert or replace into tracks(videoId,title,artists) values(?,?,?)",
                             (vid, f'Banana Remix {i}', f'Uploader {i}'))
            self.con.execute("insert or replace into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')",
                             (vid, f'Banana Remix {i}', f'Uploader {i}'))
            player.source_graph.link(self.con, vid, bad_src)
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, f'Banana Remix {i}', f'Uploader {i}', 1000 + i))
        self.con.commit()

        def score(con, cands, n, **kw):
            ranked = [dict(t, bet_score=0.75 if t['videoId'].startswith('good') else -0.9) for t in cands]
            ranked.sort(key=lambda t: -t['bet_score'])
            return ranked[:n]

        with patch.object(play_queue, 'trust_profile', return_value={'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(player.retention, 'pick', side_effect=score):
            view = player.next_tracks(current='curVid00001', view=True, explore=True)
        chosen = view['exploration']
        self.assertEqual(len(chosen), 4)
        self.assertTrue(all(t['videoId'] in good_ids for t in chosen), [t['videoId'] for t in chosen])

    def test_exploration_deduplicates_real_source_under_generic_pool_source(self):
        # M63: reuploads with distinct artist names inside one track_sources playlist
        # must still be treated as one source bucket when pool.source is generic.
        bad_src = player.source_graph.register(self.con, 'youtube', 'playlist', 'PL_BANANA', 'Her Lies')
        for i in range(20):
            vid = f'sameSrc00{i:02d}'
            self.con.execute("insert or replace into tracks(videoId,title,artists) values(?,?,?)",
                             (vid, f'Banana Copy {i}', f'Channel {i}'))
            self.con.execute("insert or replace into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')",
                             (vid, f'Banana Copy {i}', f'Channel {i}'))
            player.source_graph.link(self.con, vid, bad_src)
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, f'Banana Copy {i}', f'Channel {i}', 2000 + i))
        for i in range(6):
            vid = f'diffSrc00{i:02d}'
            sid = player.source_graph.register(self.con, 'youtube', 'playlist', f'PL_OK_{i}', f'Playlist {i}')
            self.con.execute("insert or replace into tracks(videoId,title,artists) values(?,?,?)",
                             (vid, f'Distinct {i}', f'Artist {i}'))
            self.con.execute("insert or replace into pool(videoId,title,artists,source) values(?,?,?,'youtube_recommendations')",
                             (vid, f'Distinct {i}', f'Artist {i}'))
            player.source_graph.link(self.con, vid, sid)
            self.con.execute("insert into local_audio(videoId,state,title,artists,updated) values(?,'ready',?,?,?)",
                             (vid, f'Distinct {i}', f'Artist {i}', 100 + i))
        self.con.commit()

        with patch.object(play_queue, 'trust_profile', return_value={'selection_trust': 30, 'selection_depth': 1, 'selection_metrics': {}}), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, tracks: tracks), \
             patch.object(player.retention, 'pick', side_effect=lambda c, t, n, **kw: [dict(x, bet_score=0.2) for x in t[:n]]):
            view = player.next_tracks(current='curVid00002', view=True, explore=True)
        chosen = view['exploration']
        self.assertEqual(len(chosen), 4)
        from_bad = [t for t in chosen if t['videoId'].startswith('sameSrc')]
        self.assertLessEqual(len(from_bad), 1, [t['videoId'] for t in chosen])

    # Issue #86: policy() inserted its row on every call, so a request with nothing to write still asked for SQLite's
    # write lock. While another connection held a write transaction it sat in the busy handler (120 s in the worker)
    # with both Python locks held, and then failed with 'database is locked'.

    def ready_files(self, count):
        """count ready recordings with real files, under a music.HERE of this test's own."""
        root = Path(self.tmp.name)
        for name, value in (('HERE', str(root)), ('_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set()))):
            patcher = patch.object(music, name, value)
            patcher.start(); self.addCleanup(patcher.stop)
        for index, track in enumerate(self.tracks[:count]):
            path = root / 'cache' / 'audio' / str(index) / 'audio.m4a'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'x' * 2048)
            self.con.execute("insert into local_audio(videoId,state,path,title,artists,updated) "
                             "values(?,'ready',?,?,?,?)",
                             (track['videoId'], str(path), track['title'], track['artists'], index))
        self.con.commit()

    def traced_db(self, seen, busy_s=None):
        """music.db that notes each statement with whether a transaction was open as it ran, and waits busy_s for
        another writer instead of the worker's 120 s."""
        opened = music.db

        def db():
            con = opened()
            if busy_s is not None:
                con.execute('pragma busy_timeout=%d' % (busy_s * 1000))
            con.set_trace_callback(lambda statement: seen.append((statement, con.in_transaction)))
            return con
        return patch.object(music, 'db', db)

    def test_policy_on_an_existing_row_writes_nothing_and_opens_no_transaction(self):
        play_queue.policy(self.con, self.now)
        self.con.commit()
        seen = []
        self.con.set_trace_callback(seen.append)
        self.addCleanup(self.con.set_trace_callback, None)
        plan = play_queue.policy(self.con, self.now)
        self.assertFalse(self.con.in_transaction)
        self.assertEqual([statement for statement in seen if _writes(statement)], [])
        self.assertEqual(plan['queue_target'], play_queue.INITIAL_TARGET)

    def test_a_new_database_still_gets_the_policy_row_covering_what_is_committed(self):
        self.commit(self.tracks[:5], 5)
        self.assertIsNone(self.con.execute('select 1 from queue_policy').fetchone())
        self.assertEqual(play_queue.policy(self.con, self.now)['queue_target'], 5)
        self.con.commit()
        self.assertEqual(self.con.execute('select id,target from queue_policy').fetchall(), [(1, 5)])

    def test_a_page_request_on_a_new_database_commits_the_policy_row_before_it_reads_the_pool(self):
        self.ready_files(3)
        seen = []
        with self.traced_db(seen):
            view = player.next_tracks(view=True, explore=True)
        self.assertTrue(view['exploration'])
        self.assertEqual(self.con.execute('select id,target from queue_policy').fetchall(),
                         [(1, play_queue.INITIAL_TARGET)])
        self.assertEqual(len([s for s, _ in seen if 'into queue_policy' in s]), 1)
        pool_reads = [pending for statement, pending in seen
                      if statement.startswith('select videoId,source from pool')]
        self.assertEqual(pool_reads, [False])   # the write is committed; the pool read holds no write lock

    def test_a_page_request_answers_while_another_connection_holds_the_write_lock(self):
        self.ready_files(3)
        # The first request on a new database writes the policy row and the tables it makes on demand (temb); every
        # later one finds them, which is the case here.
        self.assertEqual(len(player.next_tracks(view=True, explore=True)['exploration']), 3)
        busy_s = 4   # a request that asked for the write lock would wait all of it, then fail
        seen = []
        self.con.execute('begin immediate')   # another writer's open transaction, such as the collector's (#85)
        try:
            with self.traced_db(seen, busy_s):
                began = time.monotonic()
                view = player.next_tracks(view=True, explore=True)
                spent = time.monotonic() - began
        finally:
            self.con.rollback()
        self.assertEqual([statement for statement, _ in seen if _writes(statement)], [])
        self.assertLess(spent, busy_s)
        self.assertEqual(len(view['exploration']), 3)


def _writes(statement):
    """Whether a statement asks for SQLite's write lock: what makes a request wait behind another writer."""
    words = statement.split(None, 1)
    return bool(words) and words[0].lower() in ('begin', 'insert', 'update', 'delete', 'replace')


if __name__ == '__main__':
    unittest.main()
