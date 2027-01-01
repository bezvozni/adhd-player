"""Offline contracts for the restored music source; no accounts, audio or models."""
import ast
import importlib
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import music
import player
import page_bus
from rules import Assessment, evidence, modernity, vocal
from tests.paths import ROOT



def source_files(root):
    """Prune private/ignored runtime roots before walking; never follow reparses."""
    ignored = {'.git', '__pycache__', '.venv', 'venv', 'node_modules'}
    ignore_file = root / '.gitignore'
    root_ignored = {line.strip('/') for line in ignore_file.read_text(encoding='utf-8').splitlines()
                    if line.startswith('/') and line.endswith('/') and line.count('/') == 2}

    def plain(path):
        info = path.lstat()
        return not (stat.S_ISLNK(info.st_mode) or
                    getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    def fail(error):
        raise error

    for current, directories, files in os.walk(root, followlinks=False, onerror=fail):
        current = Path(current)
        directories[:] = [name for name in directories if name not in ignored
                          and (current != root or name not in root_ignored) and plain(current / name)]
        for name in files:
            path = current / name
            if path.suffix == '.py' and plain(path):
                yield path


class MusicRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="test-", dir=ROOT / "cache")
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        (self.home / "cache").mkdir()
        (self.home / "dev").mkdir()
        for name, value in {"DB": str(self.home / "cache" / "music.sqlite"), "HERE": str(self.home)}.items():
            p = patch.object(music, name, value)
            p.start(); self.addCleanup(p.stop)
        network = patch("urllib.request.urlopen", side_effect=AssertionError("network excluded from offline recovery tests"))
        network.start(); self.addCleanup(network.stop)
        real_db = music.db
        def tracked_db():
            con = real_db()
            self.addCleanup(con.close)
            return con
        db_patch = patch.object(music, "db", side_effect=tracked_db)
        db_patch.start(); self.addCleanup(db_patch.stop)
        music._dis_cache["at"] = 0
        prepare_patch = patch.object(player.local_audio, 'prepare')
        prepare_patch.start(); self.addCleanup(prepare_patch.stop)
        feedback_patch = patch.object(player.feedback, 'submit')
        feedback_patch.start(); self.addCleanup(feedback_patch.stop)

    def test_all_python_sources_parse(self):
        for path in source_files(ROOT):
            with self.subTest(file=path.relative_to(ROOT)):
                ast.parse(path.read_text(encoding="utf-8"), str(path))

    def test_source_scan_prunes_ignored_runtimes_before_traversal(self):
        (self.home / '.gitignore').write_text('/cache/\n/models/\n', encoding='utf-8')
        (self.home / 'source.py').write_text('pass', encoding='utf-8')
        (self.home / 'cache' / 'broken.py').write_text('not valid python!', encoding='utf-8')
        scan = os.scandir

        def guarded(path):
            if Path(path) == self.home / 'cache':
                self.fail('entered ignored runtime before filtering sources')
            return scan(path)

        with patch.object(os, 'scandir', side_effect=guarded):
            self.assertEqual(list(source_files(self.home)), [self.home / 'source.py'])

    def test_sources_import_without_network_and_keep_latest_platform_choice(self):
        import sources
        self.assertEqual({s.NAME for s in sources.ALL}, {
            "spotify_search", "soundcloud_search", "soundcloud_related", "soundcloud_playlists",
            "spotify_saved", "spotify_playlists", "spotify_artist_catalog", "spotify_recommendations",
            "youtube_home", "youtube_radio", "tiktok_foryou", "youtube_public",
            "spotify_top_tracks", "spotify_recently_played", "spotify_public_playlists"})
        for module in sources.YOUTUBE + sources.ALL:
            self.assertTrue(callable(module.step))
        for module in ("accounts", "spotify", "sc", "ytsearch", "sources.foreign", "platforms.spotify", "platforms.soundcloud"):
            importlib.import_module(module)

    def test_fresh_database_supports_empty_player(self):
        self.assertEqual(player.next_tracks(5), [])
        snapshot = player._collect_stats()   # player.stats() itself answers before the numbers exist
        self.assertEqual(snapshot["counts"], {"pool": 0, "liked": 0, "disliked": 0})
        self.assertEqual(snapshot["health"]["state"], "learning")

    def test_hotkey_watchdog_starts_current_script(self):
        from desktop import windows
        self.assertEqual(windows.KEYS_SCRIPT, ROOT / "desktop" / "windows" / "hotkeys" / "keys.py")
        with patch("psutil.process_iter", return_value=[]), patch.object(windows.subprocess, "Popen") as launch:
            self.assertTrue(windows.ensure_hotkeys(lambda *_: None))
            self.assertEqual(launch.call_args.args[0][-1], str(windows.KEYS_SCRIPT))

    def test_modernity_rejects_earlier_evidence_even_with_later_release(self):
        result = modernity.from_facts({"years": [(2025, 1, "new edition"), (2001, .9, "original release")]})
        self.assertTrue(result.hard)
        self.assertLess(result.score, modernity.PASS)
        self.assertGreaterEqual(modernity.from_facts({"years": [(2025, 1, "single")]}).score, modernity.PASS)

    def test_vocal_facts_distinguish_instrumental_from_song(self):
        self.assertLess(vocal.from_facts({"vocal": [(-.5, "instrumental")]}).score, vocal.OUT)
        self.assertGreaterEqual(vocal.from_facts({"vocal": [(.6, "vocals")]}).score, vocal.OUT)

    def test_metadata_mode_taste_does_not_require_youtube_login(self):
        con = music.db()
        con.execute("insert into liked values('yt-reference','Momentum','Fixture Artist','2026-11-23')")
        con.commit()
        with patch.object(music, "AUDIO", False), patch.object(music, "api", side_effect=AssertionError("unexpected YouTube login")):
            likes, disliked = music.taste_sets(con)
        self.assertEqual(likes, {"yt-reference"})
        self.assertEqual(disliked, set())

    def test_titles_reject_old_reworks_and_sleepy_background(self):
        for title in ("SONNE (in style of DOOM)", "Blossom (Rerecorded)", "Lofi Coding Zone"):
            self.assertTrue(music.title_rules_fail(title), title)
        self.assertFalse(music.title_rules_fail("Lockdown", "Independent Artist"))

    def metadata_verdict(self, con, track):
        with patch.object(music, "AUDIO", False), \
             patch.object(modernity, "assess", return_value=Assessment(.9, ["fixture modern"])), \
             patch.object(vocal, "assess", return_value=Assessment(.1, ["fixture instrumental"])):
            return music.verdict(con, track)

    def test_official_verdict_keeps_youtube_artist_on_first_insert(self):
        con = music.db()
        track = {"videoId": "yt-official", "title": "Momentum", "artists": [{"name": "YouTube Artist"}],
                 "videoType": "MUSIC_VIDEO_TYPE_ATV"}
        self.assertEqual(self.metadata_verdict(con, track)[0], "ok")
        self.assertEqual(con.execute("select title,artists,vtype,modern_score,vocal_score from tracks where videoId=?",
                                     (track["videoId"],)).fetchone(),
                         ("Momentum", "YouTube Artist", "MUSIC_VIDEO_TYPE_ATV", .9, .1))

    def test_official_placeholder_enriched_by_actual_youtube_metadata(self):
        con = music.db()
        con.execute("insert into tracks(videoId,title,vtype,album_id,verdict,full_seconds) values(?,?,?,?,?,?)",
                    ("yt-placeholder", "Placeholder", "MUSIC_VIDEO_TYPE_ATV", "known-album", "calm", 42))
        con.commit()
        track = {"videoId": "yt-placeholder", "title": "Actual YouTube Title",
                 "artists": [{"name": "Actual YouTube Artist"}], "videoType": "MUSIC_VIDEO_TYPE_OMV"}
        self.assertEqual(self.metadata_verdict(con, track)[0], "ok")
        self.assertEqual(con.execute("select title,artists,vtype,album_id,verdict,full_seconds from tracks where videoId=?",
                                     (track["videoId"],)).fetchone(),
                         ("Actual YouTube Title", "Actual YouTube Artist", "MUSIC_VIDEO_TYPE_OMV", "known-album", "calm", 42))

    def test_verdict_missing_metadata_never_erases_known_fields(self):
        con = music.db()
        con.execute("insert into tracks(videoId,title,artists,vtype) values(?,?,?,?)",
                    ("yt-known", "Known Title", "Known Artist", "MUSIC_VIDEO_TYPE_ATV"))
        con.commit()
        for fields in ({}, {"title": None, "artists": None, "videoType": None},
                       {"title": "", "artists": [], "videoType": ""},
                       {"title": " \t ", "artists": [{"name": "   "}]}):
            with self.subTest(fields=fields):
                self.assertEqual(self.metadata_verdict(con, {"videoId": "yt-known", **fields})[0], "ok")
                self.assertEqual(con.execute("select title,artists,vtype from tracks where videoId='yt-known'").fetchone(),
                                 ("Known Title", "Known Artist", "MUSIC_VIDEO_TYPE_ATV"))

    def test_verdict_does_not_invent_youtube_artist_from_spotify_twin(self):
        con = music.db()
        con.execute("insert into tracks(videoId,title,artists,yt_twin) values(?,?,?,?)",
                    ("sp:reference", "Momentum", "Spotify Artist", "yt-no-artist"))
        con.commit()
        track = {"videoId": "yt-no-artist", "title": "Momentum", "videoType": "MUSIC_VIDEO_TYPE_ATV"}
        self.assertEqual(self.metadata_verdict(con, track)[0], "ok")
        self.assertIsNone(con.execute("select artists from tracks where videoId=?", (track["videoId"],)).fetchone()[0])

    def test_platform_candidates_survive_database_and_queue(self):
        from sources import foreign
        con = music.db()
        self.addCleanup(con.close)
        facts = {"id": "sp:fixture", "platform": "spotify", "title": "Momentum", "artists": "Fixture Artist",
                 "years": [(2025, 1, "single")], "vocal": [(-.5, "instrumental")], "tags": "techno", "url": ""}
        with patch.object(foreign, "_youtube_twin", return_value=None), patch.object(evidence, "singer", return_value=False):
            result = foreign.to_pool(con, [facts], "spotify_search", "fixture")
        self.assertEqual(result["passed"], 1)
        # Reject malformed IDs even though current YouTube feeds support local playback.
        con.execute("insert into tracks(videoId,title,artists,verdict,vtype) values('yt-fixture','Momentum Two','Other Artist','ok','MUSIC_VIDEO_TYPE_ATV')")
        music.pool_add(con, [{"videoId": "yt-fixture", "title": "Momentum Two", "artists": "Other Artist"}], "fixture")
        with patch.object(player.retention, "pick", side_effect=lambda c, candidates, n, **kw: candidates[:n]), \
             patch.object(player.local_audio, 'ready_tracks', side_effect=lambda c, candidates: candidates):
            queue = player.next_tracks(5)
        self.assertEqual([t["videoId"] for t in queue], ["sp:fixture"])

    def test_first_approved_track_is_ready_while_next_candidate_is_checked(self):
        from sources import foreign
        from rules import Assessment
        con = music.db()
        facts = [{"id": "sp:" + name, "platform": "spotify", "title": name, "artists": "Fixture Artist",
                  "years": [(2025, 1, "single")], "tags": "instrumental", "url": ""} for name in ("first", "second")]
        def judge(con, item, detail):
            if item["id"] == "sp:second":
                self.assertEqual(con.execute("select videoId from pool").fetchall(), [("sp:first",)])
            return "ok", "fixture", (Assessment(.9, []), Assessment(.1, []))
        with patch.object(foreign, "judge", side_effect=judge):
            result = foreign.to_pool(con, facts, "spotify", "fixture")
        self.assertEqual(result["passed"], 2)

    def test_skip_is_remembered_across_uploads(self):
        con = music.db()
        self.addCleanup(con.close)
        con.execute("insert into disliked values('old-id','Momentum (Official Audio)','Fixture Artist','2026-10-25')")
        con.commit()
        self.assertTrue(music.disliked(con, {"videoId": "new-id", "title": "Momentum", "artists": "Fixture Artist"}))
        self.assertFalse(music.disliked(con, {"videoId": "other-id", "title": "Different Track", "artists": "Fixture Artist"}))

    def test_finished_collaboration_lifts_its_own_artists(self):
        con = music.db()
        for vid, arts in (("solo", "Alpha"), ("duo", "Alpha & Beta"), ("ua", "Гурт і Друзі"),
                          ("pair", "Delta, Echo"), ("other", "Gamma")):
            con.execute("insert into pool(videoId,title,artists,added_at,source) values(?,'Momentum',?,datetime('now'),'')",
                        (vid, arts))
        # finished under other uploads, as the page reports them
        for vid, arts in (("duo-upload", "Alpha & Beta"), ("ua-upload", "Гурт і Друзі")):
            con.execute("insert into plays(videoId,artists,outcome,at) values(?,?,'done',datetime('now'))", (vid, arts))
        con.execute("insert into liked values('pair-upload','Momentum','Delta & Echo','2026-12-29')")
        con.commit()
        self.assertEqual(music.affinity(con), {"solo": 1, "duo": 1, "ua": 1, "pair": 3, "other": 0})

    def test_dwell_reward_ignores_seek_position(self):
        con = music.db()
        self.addCleanup(con.close)
        music.pool_table(con)
        player.on_event({"kind": "alt_x", "videoId": "sp:skip", "title": "Momentum", "artists": "Fixture Artist",
                         "pos": 230, "dur": 240, "dwell": 3, "halfskip": True})
        row = con.execute("select heard_s,dwell_s,reward,outcome from plays").fetchone()
        self.assertEqual(row[0:2], (230, 3))
        self.assertEqual(row[3], "alt_x")
        self.assertLess(row[2], 0)

    def test_page_commands_have_single_active_recipient(self):
        with patch.dict(page_bus._queues, {}, clear=True), patch.dict(page_bus._seen, {}, clear=True), patch.object(page_bus, "_active", [None]):
            page_bus.commands_for("first")
            page_bus.commands_for("second")
            page_bus.set_active("second")
            self.assertEqual(page_bus.commands_for("first").get_nowait(), "yield")
            self.assertTrue(page_bus.commands_for("second").empty())
            page_bus.set_active("first")
            page_bus.set_active("first")
            page_bus.set_active("second")
            self.assertIsNone(page_bus.poll_command("second", timeout=0))
            self.assertTrue(page_bus.commands_for("second").empty())
            self.assertEqual(page_bus.poll_command("first", timeout=0), "yield")

    def test_next_polling_page_gets_commands_when_active_page_is_gone(self):
        with patch.dict(page_bus._queues, {}, clear=True), patch.dict(page_bus._seen, {}, clear=True), patch.object(page_bus, "_active", [None]):
            page_bus.poll_command("remaining", timeout=0)
            page_bus.poll_command("old", timeout=0)
            page_bus.set_active("old")   # the newer window starts a track and the other one pauses
            self.assertEqual(page_bus.poll_command("remaining", timeout=0), "yield")
            # The active window closes (/api/bye): the paused one holds the keys at once, before any track.
            page_bus.forget("old")
            self.assertIsNone(page_bus.poll_command("remaining", timeout=0))
            self.assertEqual(page_bus.alive(), {"pages": 1, "active": "remaining"})
            self.assertTrue(page_bus.send("pausetoggle"))
            self.assertEqual(page_bus.poll_command("remaining", timeout=0), "pausetoggle")
            # A live active page keeps the keys; one silent past SEEN_FOR (no /api/bye) loses them to the next poll.
            self.assertIsNone(page_bus.poll_command("new", timeout=0))
            self.assertEqual(page_bus.alive()["active"], "remaining")
            page_bus._seen["remaining"] -= page_bus.SEEN_FOR
            self.assertIsNone(page_bus.poll_command("new", timeout=0))
            self.assertEqual(page_bus.alive(), {"pages": 1, "active": "new"})
            self.assertTrue(page_bus.send("next"))
            self.assertEqual(page_bus.poll_command("new", timeout=0), "next")
            # A page that starts a track before its first poll arrives is opening, not gone.
            page_bus.set_active("opening")
            self.assertEqual(page_bus.poll_command("new", timeout=0), "yield")
            self.assertIsNone(page_bus.poll_command("opening", timeout=0))
            self.assertEqual(page_bus.alive()["active"], "opening")

    def fresh_bus(self):
        """A worker that has just started: no page has polled yet."""
        return (patch.dict(page_bus._queues, {}, clear=True), patch.dict(page_bus._seen, {}, clear=True),
                patch.dict(page_bus._polls, {}, clear=True), patch.object(page_bus, "_active", [None]),
                patch.object(page_bus, "_claimed", [False]))

    def test_keys_after_sleep_stay_with_the_page_whose_poll_is_open_and_a_takeover_yields_the_old_page(self):
        import threading
        import time
        q, s, polls, active, claimed = self.fresh_bus()
        with q, s, polls, active, claimed:
            page_bus.poll_command("paused", timeout=0)
            page_bus.poll_command("playing", timeout=0)
            page_bus.set_active("playing")   # it started a track; the other window paused itself
            self.assertEqual(page_bus.poll_command("paused", timeout=0), "yield")
            got = []
            waiting = threading.Thread(target=lambda: got.append(page_bus.poll_command("playing", timeout=5)))
            waiting.start()
            deadline = time.monotonic() + 2
            while not page_bus._polls.get("playing") and time.monotonic() < deadline:
                time.sleep(0.001)
            # Windows sleeps for an hour: the clock jumps while the playing window's long poll still waits.
            for pid in ("paused", "playing"):
                page_bus._seen[pid] -= 3600
            self.assertIsNone(page_bus.poll_command("paused", timeout=0))
            self.assertEqual(page_bus.alive(), {"pages": 2, "active": "playing"})
            self.assertTrue(page_bus.send("pausetoggle"))
            waiting.join(5)
            self.assertEqual(got, ["pausetoggle"])   # the pause key reaches what the listener hears
            # The playing window is really gone now (no poll open for SEEN_FOR): the paused one takes the keys and
            # the old one is told to yield, so it cannot play on beside it.
            page_bus._seen["playing"] -= page_bus.SEEN_FOR
            self.assertIsNone(page_bus.poll_command("paused", timeout=0))
            self.assertEqual(page_bus.alive()["active"], "paused")
            self.assertEqual(page_bus.commands_for("playing").get_nowait(), "yield")

    def test_a_sounding_page_takes_the_keys_from_a_page_that_only_polled(self):
        q, s, polls, active, claimed = self.fresh_bus()
        with q, s, polls, active, claimed:
            # After a worker restart the paused window happens to poll first, then the one whose music sounds.
            self.assertIsNone(page_bus.poll_command("paused", timeout=0))
            self.assertIsNone(page_bus.poll_command("playing", timeout=0, sounds=True))
            self.assertEqual(page_bus.alive()["active"], "playing")
            self.assertEqual(page_bus.poll_command("paused", timeout=0), "yield")
            self.assertTrue(page_bus.send("pausetoggle"))
            self.assertEqual(page_bus.poll_command("playing", timeout=0, sounds=True), "pausetoggle")
            # A page that started a track keeps the keys, even while another page says its music sounds.
            self.assertIsNone(page_bus.poll_command("paused", timeout=0, sounds=True))
            self.assertEqual(page_bus.alive()["active"], "playing")
            self.assertIsNone(page_bus.poll_command("paused", timeout=0))

    def test_a_page_that_polled_its_way_to_the_keys_yields_the_others_when_it_starts_a_track(self):
        q, s, polls, active, claimed = self.fresh_bus()
        with q, s, polls, active, claimed:
            page_bus.poll_command("first", timeout=0)    # a worker restart: the first page to poll holds the keys
            page_bus.poll_command("second", timeout=0)
            page_bus.set_active("first")                 # it starts a track (Next): the other window must pause
            self.assertEqual(page_bus.poll_command("second", timeout=0), "yield")
            page_bus.set_active("first")                 # its next track tells nobody again
            self.assertIsNone(page_bus.poll_command("second", timeout=0))

    def test_closing_the_active_window_hands_the_keys_at_once_to_the_most_recently_seen_open_window(self):
        q, s, polls, active, claimed = self.fresh_bus()
        with q, s, polls, active, claimed:
            for pid in ("gone", "older", "newer", "closing"):
                page_bus.poll_command(pid, timeout=0)
            page_bus.set_active("closing")   # it started a track; the other windows paused themselves
            for pid in ("gone", "older", "newer"):
                self.assertEqual(page_bus.poll_command(pid, timeout=0), "yield")
            page_bus._seen["gone"] -= page_bus.SEEN_FOR        # stopped polling long ago: closed without /api/bye
            page_bus._seen["older"] -= 1
            page_bus._seen["newer"] -= 3600                    # Windows slept while its long poll stayed open
            page_bus._polls["newer"] = 1
            page_bus.forget("closing")                          # /api/bye
            # The key pressed right after the close reaches a remaining window before any of them polls again.
            self.assertEqual(page_bus.alive(), {"pages": 2, "active": "older"})
            self.assertTrue(page_bus.send("pausetoggle"))
            # Only the keys move: the new holder is neither told to play nor to yield, and no other window is told.
            self.assertEqual(page_bus.commands_for("older").get_nowait(), "pausetoggle")
            self.assertTrue(page_bus.commands_for("older").empty())
            self.assertTrue(page_bus.commands_for("newer").empty())
            self.assertTrue(page_bus.commands_for("gone").empty())
            # A window whose poll says its music sounds still takes keys that were only handed over.
            del page_bus._polls["newer"]
            self.assertIsNone(page_bus.poll_command("newer", timeout=0, sounds=True))
            self.assertEqual(page_bus.alive()["active"], "newer")
            self.assertEqual(page_bus.commands_for("older").get_nowait(), "yield")
            # Closing a window that does not hold the keys moves nothing; closing the last one leaves none.
            page_bus.forget("older")
            self.assertEqual(page_bus.alive(), {"pages": 1, "active": "newer"})
            page_bus.forget("newer")
            self.assertEqual(page_bus.alive(), {"pages": 0, "active": None})
            self.assertFalse(page_bus.send("next"))

    def test_spotify_rating_uses_uri_library_endpoint(self):
        import spotify
        with patch.object(spotify, 'call') as send, patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube,spotify'}):
            player.on_rate(dict(videoId='sp:fixture', title='Momentum', artists='Fixture', rating='LIKE'))
        send.assert_called_once_with('PUT', 'me/library', params={'uris': 'spotify:track:fixture'})


if __name__ == "__main__":
    (ROOT / "cache").mkdir(exist_ok=True)
    unittest.main()
