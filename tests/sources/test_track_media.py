"""Issue #265: the worker finds the current track's music video, a live video, timed lyrics with a Russian
translation, and Genius notes, and answers GET /api/track-media from its cache.

Offline: YouTube Music (music.anon()) and every web answer (track_media.http.get_json) are fakes holding
recorded-style answers; the cache and the search cache go to a scratch folder under cache/.
"""
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ytmusicapi.models.lyrics import LyricLine

import music
import server
import track_media
import ytsearch
from tests.paths import CACHE
from track_media import genius, lyrics, match, translate, videos
from track_media import http as web

ARTIST, TITLE = "Mira Vale", "Liar"
CLIP_QUERY = f"{ARTIST} {TITLE} official music video"
OMV, ATV = videos.OMV, videos.ATV
OK_EMBED = {"status": "OK", "playableInEmbed": True}


def vid(name):
    """An 11-character YouTube id made from a readable name."""
    return f"{name:_<11}"[:11]


SONG = vid("liarSong")


def hit(name, title, artist=ARTIST, kind=OMV, seconds=None):
    """A video search hit as ytmusicapi returns it (search(filter="videos"))."""
    return {"resultType": "video", "videoId": vid(name), "title": title, "artists": [{"name": artist, "id": None}],
            "videoType": kind, "duration_seconds": seconds}


def track(name, title, kind, counterpart=None):
    """The first track of a watch playlist (get_watch_playlist(videoId, limit=1)["tracks"][0])."""
    out = {"videoId": vid(name), "title": title, "videoType": kind, "artists": [{"name": ARTIST, "id": "UC1"}]}
    if counterpart:
        out["counterpart"] = counterpart
    return out


class FakeYouTubeMusic:
    """The logged-out ytmusicapi client: watch playlists, lyrics, playability and search."""

    def __init__(self):
        self.watch = {}        # videoId -> watch playlist
        self.lyrics = {}       # browseId -> get_lyrics answer, or an exception
        self.blocked = set()   # videoIds that may not play inside another page
        self.song_errors = {}  # videoId -> exception raised by its playability check
        self.searches = {}     # (filter, query) -> hits
        self.calls = []

    def get_watch_playlist(self, videoId=None, limit=25):
        self.calls.append(("watch", videoId))
        answer = self.watch.get(videoId, {"tracks": [], "lyrics": None})
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get_lyrics(self, browseId, timestamps=False):
        self.calls.append(("lyrics", browseId, timestamps))
        answer = self.lyrics.get(browseId)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get_song(self, videoId):
        self.calls.append(("song", videoId))
        if videoId in self.song_errors:
            raise self.song_errors[videoId]
        if videoId in self.blocked:
            return {"playabilityStatus": {"status": "OK", "playableInEmbed": False}}
        return {"playabilityStatus": dict(OK_EMBED)}

    def search(self, query, filter=None, limit=20):
        self.calls.append(("search", filter, query))
        return list(self.searches.get((filter, query), []))

    def checked(self):
        return [c[1] for c in self.calls if c[0] == "song"]


def google(q):
    """Google Translate's gtx answer: one segment per line, a line break kept at the end of each but the last."""
    lines = q.split("\n")
    segments = [[f"RU {line}" + ("\n" if i < len(lines) - 1 else ""), line, None, None, 10]
                for i, line in enumerate(lines)]
    language = "ru" if any("\u0400" <= ch <= "\u04ff" for ch in q) else "en"
    return [segments, None, language, None, None, None, 1, [], [[language], None, [1], [language]]]


class FakeWeb:
    """track_media.http.get_json: LRCLIB, Genius and Google Translate answers by URL; an exception value is raised."""

    def __init__(self):
        self.lrclib_get = None
        self.lrclib_search = []
        self.genius_search = {"meta": {"status": 200}, "response": {"sections": [{"type": "song", "hits": []}]}}
        self.genius_song = {}
        self.genius_referents = {}
        self.google = google
        self.calls = []
        self.on_call = None

    def __call__(self, url, params=None, headers=None, timeout=10):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        if self.on_call:
            self.on_call(url)
        if url == lyrics.LRCLIB + "/get":
            answer = self.lrclib_get
        elif url == lyrics.LRCLIB + "/search":
            answer = self.lrclib_search
        elif url == genius.API + "/search/song":
            answer = self.genius_search
        elif url.startswith(genius.API + "/songs/"):
            answer = self.genius_song.get(int(url.rsplit("/", 1)[1]))
        elif url == genius.API + "/referents":
            answer = self.genius_referents.get(params["song_id"])
        elif url == translate.URL:
            answer = self.google(params["q"]) if callable(self.google) else self.google
        else:
            raise AssertionError(f"unexpected request {url}")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def urls(self):
        return [c[0] for c in self.calls]


def genius_hit(song_id, title, artist, url=None):
    return {"index": "song", "type": "song", "result": {
        "id": song_id, "title": title, "primary_artist": {"name": artist, "id": song_id + 1000},
        "url": url or f"https://genius.com/{artist.replace(' ', '-')}-{title.replace(' ', '-')}-lyrics"}}


def referent(fragment, body):
    return {"fragment": fragment, "annotations": [{"body": {"plain": body}}]}


TIMED = {"lyrics": [LyricLine("I was a liar", 9200, 10630, 1), LyricLine("I gave in to the fire", 10680, 12540, 2),
                    LyricLine("♪", 12540, 20000, 3), LyricLine("I know I should've fought it", 20000, 23100, 4)],
         "source": "Source: LyricFind", "hasTimestamps": True}
LRC = ("[00:09.20]I was a liar\n"
       "[00:10.68][00:40.00]I gave in to the fire\n"
       "[00:12.54]\n"
       "[00:20.00]I know I should've fought it\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="test-track-media-", dir=CACHE)
        self.addCleanup(self.tmp.cleanup)
        self.yt, self.web = FakeYouTubeMusic(), FakeWeb()
        for target, name, value in (
                (music, "HERE", self.tmp.name), (music, "DB", str(Path(self.tmp.name) / "fixture.sqlite")),
                (music, "anon", lambda: self.yt), (music, "log", MagicMock()),
                (music, "retry", lambda fn, *a, **k: fn(*a, **k)), (ytsearch, "MIN_GAP_S", 0),
                (web, "get_json", self.web), (track_media, "BACKGROUND", False)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        track_media._queue.clear()
        track_media._running.clear()
        track_media._unsaved.clear()
        self.addCleanup(track_media._queue.clear)
        self.addCleanup(track_media._unsaved.clear)

    def watch(self, song=SONG, tracks=(), browse_id=None):
        self.yt.watch[song] = {"tracks": list(tracks), "lyrics": browse_id}

    def find_lyrics(self, song=SONG, duration=200):
        t = track_media.Track(song, ARTIST, TITLE, duration)
        return lyrics.find(song, ARTIST, TITLE, duration, t.watch)


class LyricsTests(Base):
    def test_timed_youtube_music_lyrics_have_line_times_and_estimated_word_times(self):
        self.watch(browse_id="MPLYt_liar")
        self.yt.lyrics["MPLYt_liar"] = TIMED
        found = self.find_lyrics()
        self.assertEqual((found["source"], found["credit"], found["timed"], found["language"]),
                         ("YouTube Music", "Source: LyricFind", True, "other"))
        self.assertIs(found["words_estimated"], True)
        self.assertEqual([(ln["text"], ln["start"], ln["end"]) for ln in found["lines"]],
                         [("I was a liar", 9.2, 10.63), ("I gave in to the fire", 10.68, 12.54),
                          ("I know I should've fought it", 20.0, 23.1)])   # the ♪ line is dropped
        for line in found["lines"]:
            words = line["words"]
            self.assertEqual([w["text"] for w in words], line["text"].split())
            self.assertEqual(words[0]["start"], line["start"])
            self.assertTrue(all(line["start"] <= w["start"] <= w["end"] <= line["end"] for w in words))
            self.assertTrue(all(a["end"] == b["start"] for a, b in zip(words, words[1:])))
        self.assertIn(("lyrics", "MPLYt_liar", True), self.yt.calls)
        self.assertEqual(self.web.calls, [])   # LRCLIB is not asked when YouTube Music has timed lyrics

    def test_lrclib_synced_lyrics_when_youtube_music_has_only_plain_text(self):
        self.watch(browse_id="MPLYt_plain")
        self.yt.lyrics["MPLYt_plain"] = {"lyrics": "I was a liar\nI gave in to the fire", "source": "Source: X",
                                         "hasTimestamps": False}
        self.web.lrclib_get = {"id": 7, "trackName": TITLE, "artistName": ARTIST, "duration": 42.0,
                               "instrumental": False, "plainLyrics": "I was a liar", "syncedLyrics": LRC}
        found = self.find_lyrics(duration=42)
        self.assertEqual((found["source"], found["credit"], found["timed"]), ("LRCLIB", "LRCLIB", True))
        self.assertEqual([(ln["text"], ln["start"], ln["end"]) for ln in found["lines"]], [
            ("I was a liar", 9.2, 10.68),
            ("I gave in to the fire", 10.68, 12.54),              # the empty line at 12.54 only ends it
            ("I know I should've fought it", 20.0, 40.0),
            ("I gave in to the fire", 40.0, 42.0)])               # second tag of one line; last line capped at the end
        url, params, headers = self.web.calls[0]
        self.assertEqual((url, params), (lyrics.LRCLIB + "/get",
                                         {"artist_name": ARTIST, "track_name": TITLE, "duration": 42}))
        self.assertIn("ADHD Player", headers["User-Agent"])

    def test_lrclib_search_takes_the_closest_duration_with_synced_lyrics(self):
        self.web.lrclib_get = None   # 404
        self.web.lrclib_search = [
            {"trackName": TITLE, "artistName": ARTIST, "duration": 260, "syncedLyrics": "[00:01.00]far off"},
            {"trackName": "Other song", "artistName": ARTIST, "duration": 200, "syncedLyrics": "[00:01.00]other"},
            {"trackName": TITLE, "artistName": ARTIST, "duration": 200.4, "plainLyrics": "no times"},
            {"trackName": f"{TITLE} (Remastered)", "artistName": ARTIST, "duration": 202.5,
             "syncedLyrics": "[00:01.00]the one\n[00:03.00]second"}]
        found = self.find_lyrics(duration=200)
        self.assertEqual([ln["text"] for ln in found["lines"]], ["the one", "second"])
        self.assertEqual(found["lines"][-1]["end"], 8.0)   # last line + 5 s

    def test_an_instrumental_on_lrclib_has_no_lyrics(self):
        self.watch(browse_id=None)
        self.web.lrclib_get = {"trackName": TITLE, "duration": 200, "instrumental": True, "plainLyrics": None,
                               "syncedLyrics": None}
        self.assertIsNone(self.find_lyrics())
        self.assertNotIn(lyrics.LRCLIB + "/search", self.web.urls())

    def test_plain_text_is_the_untimed_fallback(self):
        self.watch(browse_id="MPLYt_plain")
        self.yt.lyrics["MPLYt_plain"] = {"lyrics": "I was a liar\n\n♪\nI gave in to the fire\n", "source": None,
                                         "hasTimestamps": False}
        found = self.find_lyrics()
        self.assertEqual((found["source"], found["credit"], found["timed"]), ("YouTube Music", "YouTube Music", False))
        self.assertEqual(found["lines"], [{"text": "I was a liar", "start": None, "end": None},
                                          {"text": "I gave in to the fire", "start": None, "end": None}])
        self.web.lrclib_search = []
        self.yt.watch.clear()
        self.web.lrclib_get = {"trackName": TITLE, "duration": 200, "plainLyrics": "Only plain\nlines"}
        found = self.find_lyrics()
        self.assertEqual((found["source"], found["timed"], len(found["lines"])), ("LRCLIB", False, 2))

    def test_russian_lyrics_are_marked_russian(self):
        self.watch(browse_id="MPLYt_ru")
        self.yt.lyrics["MPLYt_ru"] = {"lyrics": [LyricLine("Я был лжецом, OK", 1000, 2000, 1)], "source": None,
                                      "hasTimestamps": True}
        self.assertEqual(self.find_lyrics()["language"], "ru")
        self.assertEqual(lyrics.language(["Він був брехуном, їй не вірив"]), "other")   # Ukrainian is translated

    def test_nothing_found_while_a_source_failed_is_a_failure_not_no_lyrics(self):
        self.watch(browse_id="MPLYt_x")
        self.yt.lyrics["MPLYt_x"] = ConnectionError("offline")
        self.web.lrclib_get = web.Failed("HTTP 503")
        with self.assertRaises(web.Failed):
            self.find_lyrics()
        self.web.lrclib_get = {"trackName": TITLE, "duration": 200, "syncedLyrics": "[00:01.00]found anyway"}
        self.assertEqual(self.find_lyrics()["lines"][0]["text"], "found anyway")

    def test_plain_text_found_while_a_better_source_failed_is_shown_but_tried_again(self):
        self.watch(browse_id="MPLYt_plain")
        self.yt.lyrics["MPLYt_plain"] = {"lyrics": "I was a liar", "source": None, "hasTimestamps": False}
        self.web.lrclib_get = web.Failed("timed out")   # LRCLIB might have had the timed lyrics
        with self.assertRaises(web.Partial) as caught:
            self.find_lyrics()
        self.assertEqual((caught.exception.value["source"], caught.exception.value["timed"]), ("YouTube Music", False))
        self.yt.lyrics["MPLYt_plain"] = ConnectionError("offline")   # YouTube Music might have had them
        self.web.lrclib_get = {"trackName": TITLE, "duration": 200, "plainLyrics": "I was a liar"}
        with self.assertRaises(web.Partial) as caught:
            self.find_lyrics()
        self.assertEqual((caught.exception.value["source"], caught.exception.value["timed"]), ("LRCLIB", False))

    def test_an_lrclib_search_answer_of_another_shape_is_a_failure(self):
        self.web.lrclib_search = {"error": "busy"}
        with self.assertRaises(web.Failed):
            self.find_lyrics()


class WordTimeTests(unittest.TestCase):
    def test_each_word_gets_a_share_proportional_to_its_letters_plus_one(self):
        words = lyrics.words("ab, abcd", 0.0, 10.0)
        span = 0.38 * len("ab, abcd") + 0.4                # 3.44 s: the line lasts longer than its words
        self.assertEqual(words, [{"text": "ab,", "start": 0.0, "end": round(span * 3 / 8, 2)},
                                 {"text": "abcd", "start": round(span * 3 / 8, 2), "end": round(span, 2)}])

    def test_a_held_last_note_does_not_stretch_the_words(self):
        self.assertEqual(lyrics.words("Hello", 10.0, 20.0), [{"text": "Hello", "start": 10.0, "end": 12.3}])
        quick = lyrics.words("I was a liar", 9.2, 10.63)   # sung faster than the cap: the words fill the line
        self.assertEqual((quick[0]["start"], quick[-1]["end"]), (9.2, 10.63))


class VideoTests(Base):
    def test_the_song_itself_is_the_clip_when_it_is_the_official_video(self):
        self.watch(tracks=[track("liarSong", "Liar", OMV)])
        self.assertEqual(videos.clip(SONG, ARTIST, TITLE, track_media.Track(SONG, ARTIST, TITLE, 200).watch),
                         {"id": SONG, "title": "Liar", "channel": ARTIST})
        self.assertFalse([c for c in self.yt.calls if c[0] == "search"])

    def test_an_audio_track_gives_its_official_video_counterpart(self):
        self.watch(tracks=[track("liarSong", "Liar", ATV, counterpart=track("liarClip", "Liar (Official Video)", OMV))])
        found = videos.clip(SONG, ARTIST, TITLE, track_media.Track(SONG, ARTIST, TITLE, 200).watch)
        self.assertEqual(found["id"], vid("liarClip"))

    def test_search_skips_lyric_live_and_cover_videos(self):
        self.watch(tracks=[track("liarSong", "Liar", ATV)])
        self.yt.searches[("videos", CLIP_QUERY)] = [
            hit("lyricVid", "Mira Vale - Liar (Lyrics)"),
            hit("liveVid", "Mira Vale - Liar (Live at Paradiso)"),
            hit("coverVid", "Liar - Mira Vale cover", artist="Someone Else"),
            hit("otherSong", "Mira Vale - Fire (Official Video)"),
            hit("fanVid", "Liar", artist="Random Fan"),
            hit("plainVid", "Mira Vale - Liar"),
            hit("officVid", "Mira Vale - Liar [Official Music Video]")]
        found = videos.clip(SONG, ARTIST, TITLE, track_media.Track(SONG, ARTIST, TITLE, 200).watch)
        self.assertEqual(found, {"id": vid("officVid"), "title": "Mira Vale - Liar [Official Music Video]",
                                 "channel": ARTIST})
        self.assertEqual(self.yt.checked(), [vid("officVid")])

    def test_the_plain_search_is_tried_when_the_first_finds_no_video(self):
        self.yt.searches[("videos", f"{ARTIST} {TITLE}")] = [hit("plainOne", "Mira Vale - Liar")]
        self.assertEqual(videos.clip(None, ARTIST, TITLE, lambda: {})["id"], vid("plainOne"))
        self.yt.searches[("videos", f"{ARTIST} Fire official music video")] = [hit("firstOne", "Mira Vale - Fire")]
        self.yt.calls.clear()
        self.assertEqual(videos.clip(None, ARTIST, "Fire", lambda: {})["id"], vid("firstOne"))
        self.assertEqual(len([c for c in self.yt.calls if c[0] == "search"]), 1)

    def test_a_word_of_the_song_title_is_not_a_reason_to_skip(self):
        song = {"title": "Live Forever"}
        self.assertTrue(videos.clip_score(hit("x", "Mira Vale - Live Forever (Official Video)"), ARTIST, song["title"]))
        self.assertFalse(videos.clip_score(hit("x", "Mira Vale - Live Forever (Live)"), ARTIST, song["title"]))

    def test_a_searched_video_is_the_artists_own_upload_or_marked_official(self):
        ugc = "MUSIC_VIDEO_TYPE_UGC"
        for name, title, channel, good in (
                ("warEdit", "Battle footage 2022 | Mira Vale - Liar", "Edits Channel", False),
                ("subtitled", "Liar / Mira Vale 日本語字幕", "Subtitle Fan", False),
                ("ruCover", "Mira Vale - Liar (кавер)", "Mira Vale", False),
                ("ruLyrics", "Mira Vale - Liar (текст песни)", "Mira Vale", False),
                ("ownUpload", "Mira Vale - Liar", ARTIST, True),
                ("vevo", "Mira Vale - Liar", "MiraValeVEVO", True),
                ("label", "Mira Vale - Liar (Official Video)", "Some Label Records", True)):
            with self.subTest(name):
                self.assertEqual(bool(videos.clip_score(hit(name, title, artist=channel, kind=ugc), ARTIST, TITLE)),
                                 good)
        piano_cover = hit("piano", "Liar (Mira Vale)", artist="Piano Player")   # the pianist's own official video
        self.assertFalse(videos.clip_score(piano_cover, ARTIST, TITLE))
        own = videos.clip_score(hit("own", "Liar"), ARTIST, TITLE)
        reupload = videos.clip_score(hit("re", "Mira Vale - Liar (Official Video 4K)", artist="Fan", kind=ugc),
                                     ARTIST, TITLE)
        self.assertGreater(own, reupload)

    def test_a_fan_channel_that_holds_the_artists_name_is_not_the_artist(self):
        for channel, own in (("Mira Vale", True), ("Mira Vale Official", True), ("The Mira Vale", True),
                             ("MiraValeVEVO", True), ("Mira Vale - Topic", True), ("Mira Vale Brasil", False),
                             ("Mira Vale fan channel", False), ("Best of Mira Vale", False)):
            with self.subTest(channel):
                clip = hit("x", "Mira Vale - Liar", artist=channel)
                self.assertEqual((videos.own_channel(clip, ARTIST), bool(videos.clip_score(clip, ARTIST, TITLE))),
                                 (own, own))
        fan, own = (hit(n, "Mira Vale - Liar (Live)", artist=a) for n, a in (("fan", "Mira Vale Brasil"), ("own", ARTIST)))
        self.yt.searches[("videos", f"{ARTIST} {TITLE} live")] = [fan, own]
        self.assertEqual(videos.live(SONG, ARTIST, TITLE, 200)["id"], vid("own"))

    def test_a_song_title_that_holds_the_artists_name_does_not_name_the_artist(self):
        cover = hit("x", "Killer Queen (Official Video)", artist="Someone")
        self.assertFalse(videos.clip_score(cover, "Queen", "Killer Queen"))
        self.assertFalse(videos.live_ok(hit("x", "Killer Queen live", artist="Someone"), "Queen", "Killer Queen"))
        self.assertTrue(videos.clip_score(hit("x", "Queen - Killer Queen (Official Video)", artist="A Label"), "Queen",
                                          "Killer Queen"))
        self.assertTrue(videos.clip_score(hit("x", "Killer Queen", artist="Queen Official"), "Queen", "Killer Queen"))

    def test_another_performers_official_video_is_not_the_clip(self):
        for title, good in (("Mira Vale: Liar (Holy Howlers Official Video)", False),
                            ("Holy Howlers - Liar (Mira Vale) [Official Video]", False),
                            ("Mira Vale - Liar official fan edit", False),
                            ("Mira Vale - Liar (Official Video) [4K Remastered]", True),
                            ("Mira Vale - Liar (Официальный клип, 2019)", True),
                            ("Mira Vale - Liar (премьера клипа)", True)):
            with self.subTest(title):
                self.assertEqual(bool(videos.clip_score(hit("x", title, artist="Uploads"), ARTIST, TITLE)), good)
        self.assertTrue(videos.clip_score(hit("x", "Cranberries - Zombie (Official Video)", artist="Uploads"),
                                          "The Cranberries", "Zombie"))

    def test_the_artists_channel_in_another_script_is_known_by_its_id(self):
        self.yt.searches[("videos", CLIP_QUERY)] = [dict(hit("roman", "Liar", artist="Mira Veil"),
                                                         artists=[{"name": "Mira Veil", "id": "UC1"}])]
        self.watch(tracks=[track("liarSong", "Liar", ATV)])   # its artist's id is UC1 too
        self.assertFalse(videos.clip_score(hit("x", "Liar", artist="Mira Veil"), ARTIST, TITLE))
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        self.assertEqual(track_media.lookup(SONG, ARTIST, TITLE, 200)["clip"]["id"], vid("roman"))

    def test_a_name_without_its_the_is_not_a_word_in_another_name(self):
        for title in ("Warren Haynes Band - The Weight (Live)", "The Weight Band - The Weight (Live)",
                      "Aretha Franklin & her band - The Weight (live 1969)"):
            self.assertFalse(videos.live_ok(hit("x", title, artist="Someone"), "The Band", "The Weight"), title)
        for title in ("The Band - The Weight (Live)", "Band - The Weight (Live)"):
            self.assertTrue(videos.live_ok(hit("x", title, artist="Someone"), "The Band", "The Weight"), title)

    def test_a_song_named_like_its_artist_and_a_sequel_are_told_apart(self):
        for title, artist, song, good in (
                ("Rammstein - Deutschland (Official Video)", "Rammstein", "Rammstein", False),
                ("Rammstein - Rammstein (Official Video)", "Rammstein", "Rammstein", True),
                ("Rammstein (Official Video)", "Rammstein", "Rammstein", True),
                ("The Unforgiven II (Official Music Video)", "Metallica", "The Unforgiven", False),
                ("The Unforgiven (Official Music Video)", "Metallica", "The Unforgiven", True),
                ("Song 2", "Blur", "Song 2", True),
                ("Live - Lightning Crashes", "Live", "Lightning Crashes", True),
                ("Song (Official Video) from the album X", "Metallica", "Song", True)):
            with self.subTest(title, song=song):
                self.assertEqual(bool(videos.clip_score(hit("x", title, artist=artist), artist, song)), good)
        self.assertTrue(videos.live_ok(hit("x", "Live - Lightning Crashes (Live)", artist="Live"), "Live", "Lightning Crashes"))
        for title, artist, song, channel, good in (
                ("What's Up - 4 Non Blondes (Live)", "4 Non Blondes", "What's Up", "Someone", True),
                ("The Who - My Generation, 8 June 1967 live", "The Who", "My Generation", "Someone", True),
                ("Mira Vale - Liar (Part II) (Live)", ARTIST, TITLE, ARTIST, False),
                ("Mira Vale - Liar, Pt. 2 (Live)", ARTIST, TITLE, ARTIST, False),
                ("Mira Vale - Liar - Part II (Live)", ARTIST, TITLE, ARTIST, False),
                ("Metallica - The Unforgiven III (Live)", "Metallica", "The Unforgiven", "Metallica", False),
                ("Iron Maiden (Live Long Beach Arena)", "Iron Maiden", "Iron Maiden", "Iron Maiden", True),
                ("Iron Maiden (Live Long Beach Arena)", "Iron Maiden", "Iron Maiden", "Someone", False)):
            with self.subTest(title, channel=channel):
                self.assertEqual(videos.live_ok(hit("x", title, artist=channel), artist, song), good)
        self.assertTrue(videos.clip_score(hit("x", "Kryptonite - 3 Doors Down (Official Video)", artist="A Label"),
                                          "3 Doors Down", "Kryptonite"))
        self.assertTrue(match.contains("Rock and Roll (Remaster)", "Rock & Roll"))
        self.assertTrue(match.contains("Liar (Official Video)", "Liar (Radio Edit)"))

    def test_teasers_albums_and_far_longer_videos_are_not_the_clip(self):
        for words in ("Full Album", "teaser", "Trailer", "Making Of", "behind the scenes", "Dance Practice", "тизер",
                      "полный альбом"):
            with self.subTest(words):
                self.assertFalse(videos.clip_score(hit("x", f"Mira Vale - Liar ({words})"), ARTIST, TITLE))
        for words in ("Audio", "Visualizer"):
            self.assertFalse(videos.live_ok(hit("x", f"Mira Vale - Liar (Live) {words}"), ARTIST, TITLE))
        self.yt.searches[("videos", CLIP_QUERY)] = [hit("hour", "Mira Vale - Liar", seconds=3600),
                                                 hit("teaser", "Mira Vale - Liar", seconds=30),
                                                             hit("right", "Mira Vale - Liar", seconds=260)]
        found = videos.clip(SONG, ARTIST, TITLE, lambda: {}, 200)
        self.assertEqual(found["id"], vid("right"))

    def test_a_refusal_to_answer_about_a_video_is_not_a_video_that_may_not_play(self):
        with patch.object(self.yt, "get_song", lambda v: self.said):
            for self.said in ({}, None, {"playabilityStatus": {"status": "LOGIN_REQUIRED",
                                                               "reason": "Sign in to confirm you\u2019re not a bot"}}):
                with self.subTest(self.said), self.assertRaises(web.Failed):
                    videos.embeddable(SONG)
            self.said = {"playabilityStatus": {"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm your age"}}
            self.assertFalse(videos.embeddable(SONG))

    def test_an_unembeddable_candidate_is_skipped_for_the_next(self):
        self.watch(tracks=[track("liarSong", "Liar", OMV)])
        self.yt.blocked.add(SONG)
        self.yt.searches[("videos", CLIP_QUERY)] = [hit("officVid", "Mira Vale - Liar (Official Video)")]
        found = videos.clip(SONG, ARTIST, TITLE, track_media.Track(SONG, ARTIST, TITLE, 200).watch)
        self.assertEqual(found["id"], vid("officVid"))
        self.assertEqual(self.yt.checked(), [SONG, vid("officVid")])

    def test_a_search_hit_found_while_the_official_video_could_not_be_checked_is_tried_again(self):
        self.yt.searches[("videos", CLIP_QUERY)] = [hit("plainVid", "Mira Vale - Liar")]
        self.watch(tracks=[track("liarSong", "Liar", OMV)])
        self.yt.song_errors[SONG] = ConnectionError("offline")
        with self.assertRaises(web.Partial) as caught:
            videos.clip(SONG, ARTIST, TITLE, track_media.Track(SONG, ARTIST, TITLE, 200).watch)
        self.assertEqual(caught.exception.value["id"], vid("plainVid"))

        def offline():
            raise ConnectionError("offline")
        with self.assertRaises(web.Partial) as caught:   # the watch playlist would have named the official video
            videos.clip(SONG, ARTIST, TITLE, offline)
        self.assertEqual(caught.exception.value["id"], vid("plainVid"))
        self.yt.searches[("videos", f"{ARTIST} {TITLE} live")] = [
            hit("glasto", "Mira Vale - Liar (Glastonbury 2025)"), hit("kexp", "Mira Vale - Liar (Live on KEXP)")]
        self.yt.song_errors[vid("glasto")] = ConnectionError("offline")
        with self.assertRaises(web.Partial) as caught:
            videos.live(SONG, ARTIST, TITLE, 200)
        self.assertEqual(caught.exception.value["id"], vid("kexp"))

    def test_at_most_four_videos_are_checked(self):
        self.yt.searches[("videos", CLIP_QUERY)] = [hit(f"blocked{i}", f"Mira Vale - Liar (cut {i})")
                                                             for i in range(6)]
        self.yt.blocked.update(vid(f"blocked{i}") for i in range(6))
        self.assertIsNone(videos.clip(None, ARTIST, TITLE, lambda: {}))
        self.assertEqual(len(self.yt.checked()), videos.MAX_CHECKS)

    def test_live_takes_a_live_video_of_the_same_song_and_artist(self):
        self.yt.searches[("videos", f"{ARTIST} {TITLE} live")] = [
            hit("coverLive", "Liar (cover) live at the pub", artist="Mira Vale Fans"),
            hit("otherArt", "Liar - live", artist="Other Band"),
            hit("studio", "Mira Vale - Liar (Official Video)"),
            hit("fullShow", "Mira Vale - Liar + full concert", seconds=5400),
            hit("glasto", "Mira Vale - Liar (Glastonbury 2025)", seconds=250),
            hit("tinyDesk", "Mira Vale: Tiny Desk Concert - Liar", seconds=900)]
        found = videos.live(SONG, ARTIST, TITLE, 200, {SONG})
        self.assertEqual(found, {"id": vid("glasto"), "title": "Mira Vale - Liar (Glastonbury 2025)",
                                 "channel": ARTIST})
        self.assertEqual(self.yt.checked(), [vid("glasto")])   # the full concert is longer than 3 × the song


    def test_live_prefers_the_artists_own_video_and_knows_russian_words(self):
        ugc = "MUSIC_VIDEO_TYPE_UGC"
        self.yt.searches[("videos", f"{ARTIST} {TITLE} live")] = [
            hit("ruCover", "Mira Vale - Liar (кавер, концерт)", artist="Pub Band", kind=ugc, seconds=240),
            hit("fanCam", "Mira Vale - Liar (концерт в Уфе)", artist="Fan Cam", kind=ugc, seconds=240),
            hit("ownLive", "Mira Vale - Liar (Live)", seconds=250)]
        self.assertEqual(videos.live(SONG, ARTIST, TITLE, 200)["id"], vid("ownLive"))
        self.assertTrue(videos.live_ok(self.yt.searches[("videos", f"{ARTIST} {TITLE} live")][1], ARTIST, TITLE))
        self.assertFalse(videos.live_ok(self.yt.searches[("videos", f"{ARTIST} {TITLE} live")][0], ARTIST, TITLE))


class TranslateTests(Base):
    def test_lines_go_in_chunks_under_the_url_limit_and_come_back_in_order(self):
        lines = [f"line number {i} of the song" for i in range(40)]
        with patch.object(translate, "MAX_URL", 400):
            ru = translate.to_russian(lines)
        self.assertEqual(ru, [f"RU {line}" for line in lines])
        asked = [c for c in self.web.calls if c[0] == translate.URL]
        self.assertGreater(len(asked), 1)
        for url, params, _ in asked:
            self.assertLessEqual(len(web.url_with(url, params)), 400)
            self.assertEqual({k: params[k] for k in ("client", "sl", "tl", "dt")},
                             {"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t"})

    def test_a_chunk_that_comes_back_with_another_line_count_goes_in_halves(self):
        def merging(q):
            answer = google(q)
            if "\n" in q:   # Google joined two lines into one
                answer[0] = [[seg[0].replace("\n", " ", 1) if i == 0 else seg[0]] + seg[1:]
                             for i, seg in enumerate(answer[0])]
            return answer
        self.web.google = merging
        self.assertEqual(translate.to_russian(["one", "two", "three"]), ["RU one", "RU two", "RU three"])
        self.assertEqual([c[1]["q"] for c in self.web.calls], ["one\ntwo\nthree", "one", "two\nthree", "two", "three"])

    def test_a_long_note_is_cut_for_the_request_and_joined_back(self):
        note = " ".join(["Это длинное предложение о песне."] * 40) + "\nSecond paragraph."
        self.web.google = lambda q: [[[f"<{q}>", q, None, None, 10]], None, "en"]
        with patch.object(translate, "MAX_URL", 900):
            ru = translate.to_russian([note])
        self.assertGreater(len(self.web.calls), 1)
        self.assertEqual(ru[0].count("\n"), 1)
        self.assertEqual(ru[0].replace("<", "").replace(">", ""), note)

    def test_text_google_finds_russian_is_not_translated(self):
        self.assertIsNone(translate.to_russian(["Я был лжецом"]))
        lyr = {"language": "ru", "lines": [{"text": "Я был лжецом"}]}
        self.assertEqual(translate.texts_of(lyr, None), ([], [], ""))

    def test_halving_stops_after_a_number_of_requests_and_leaves_the_rest_untranslated(self):
        self.web.google = lambda q: [[["RU " + q.replace("\n", " "), q, None, None, 10]], None, "en"]   # always one line
        ru = translate.to_russian([f"line {i}" for i in range(60)])
        self.assertEqual(len(ru), 60)
        self.assertIn("", ru)
        self.assertLessEqual(len(self.web.calls), 1 + translate.MAX_SPLITS)
        with self.assertRaises(web.Partial) as caught:   # shown, and tried again later
            translate.for_track([f"line {i}" for i in range(60)], [], "")
        self.assertEqual(len(caught.exception.value["lines"]), 60)

    def test_an_empty_translation_is_a_failure(self):
        self.web.google = [[], None, "en"]
        with self.assertRaises(web.Failed):
            translate.to_russian(["one"])

    def test_a_failure_raises_so_nothing_gets_a_russian_line(self):
        self.web.google = web.Failed("HTTP 429")
        with self.assertRaises(web.Failed):
            translate.to_russian(["I was a liar"])
        self.web.google = {"unexpected": "shape"}
        with self.assertRaises(web.Failed):
            translate.to_russian(["I was a liar"])


class GeniusTests(Base):
    def setUp(self):
        super().setUp()
        self.web.genius_search["response"]["sections"][0]["hits"] = [
            genius_hit(11, "Liar (Remix)", "DJ Other"),
            genius_hit(12, "Mira Vale - Liar (Русский перевод)", "Genius Russian Translations"),
            genius_hit(13, "Liar", "Mira Vale & Friend", url="https://genius.com/Mira-vale-liar-lyrics")]
        self.web.genius_song[13] = {"response": {"song": {"id": 13, "url": "https://genius.com/Mira-vale-liar-lyrics",
                                                          "description": {"plain": "A song about honesty."}}}}
        self.web.genius_referents[13] = {"response": {"referents": [
            referent("I was a liar", "She admits it."),
            referent("gave in to the fire", "The fire is temptation."),
            referent("Not a line of this song", "Lost note."),
            referent("I know I should've fought it\nAt least I'm being honest", "Regret."),
            {"fragment": "empty", "annotations": [{"body": {"plain": "  "}}]},
            {"fragment": "no annotations"}]}}

    def test_the_matching_song_gives_its_description_and_notes(self):
        found = genius.find(ARTIST, TITLE)
        self.assertEqual(found["url"], "https://genius.com/Mira-vale-liar-lyrics")
        self.assertEqual(found["about"], "A song about honesty.")
        self.assertEqual([n["fragment"] for n in found["notes"]],
                         ["I was a liar", "gave in to the fire", "Not a line of this song",
                          "I know I should've fought it\nAt least I'm being honest"])
        search = self.web.calls[0]
        self.assertEqual(search[1], {"q": f"{ARTIST} {TITLE}", "per_page": 5})
        self.assertEqual(search[2]["Accept"], "application/json")
        self.assertIn("Mozilla", search[2]["User-Agent"])
        self.assertEqual(self.web.calls[2][1], {"song_id": 13, "text_format": "plain", "per_page": 50})

    def test_notes_point_at_the_line_their_fragment_starts_in(self):
        lines = [{"text": t} for t in ("I was a liar", "I gave in to the fire", "I know I should've fought it")]
        self.assertEqual([genius.line_index(f, lines) for f in (
            "I was a liar", "gave in to the fire", "Not a line of this song",
            "I know I should’ve fought it\nAt least", "I was a liar I gave in")], [0, 1, None, 2, 0])

    def test_a_short_line_that_begins_the_fragment_loses_to_the_longer_one(self):
        lines = [{"text": t} for t in ("Oh", "I was a liar", "Oh my god what a day", "said the man", "Oh my god")]
        self.assertEqual(genius.line_index("Oh my god what a day, said the man", lines), 2)
        self.assertEqual(genius.line_index("Oh, she left", lines), 0)

    def test_no_matching_song_is_null(self):
        self.web.genius_search["response"]["sections"][0]["hits"] = [genius_hit(11, "Liar", "Someone Else"),
                                                                     genius_hit(12, "Liars", ARTIST)]
        self.assertIsNone(genius.find(ARTIST, TITLE))
        self.assertEqual(self.web.urls(), [genius.API + "/search/song"])

    def test_malformed_answers_never_escape_as_exceptions(self):
        for answer in ({"response": "oops"}, ["not", "an", "object"], {"response": {"sections": "x"}}):
            with self.subTest(answer=answer):
                self.web.genius_search = answer
                with self.assertRaises(web.Failed):
                    genius.find(ARTIST, TITLE)
        self.web.genius_search = {"response": {"sections": [{"hits": [{"result": None}, "junk"]}]}}
        self.assertIsNone(genius.find(ARTIST, TITLE))
        self.web.genius_search = {"response": {"sections": [{"hits": [genius_hit(13, "Liar", ARTIST)]}]}}
        self.web.genius_song[13] = {"response": ["odd"]}
        self.web.genius_referents[13] = {"response": {"referents": [{"fragment": 5}, None, referent("ok", "fine")]}}
        self.assertEqual(genius.find(ARTIST, TITLE)["notes"], [{"fragment": "ok", "text": "fine"}])


class LookupTests(Base):
    def setUp(self):
        super().setUp()
        self.watch(tracks=[track("liarSong", "Liar", OMV)], browse_id="MPLYt_liar")
        self.yt.lyrics["MPLYt_liar"] = TIMED
        self.yt.searches[("videos", f"{ARTIST} {TITLE} live")] = [
            hit("glasto", "Mira Vale - Liar (Glastonbury 2025)", seconds=250)]
        self.web.genius_search["response"]["sections"][0]["hits"] = [genius_hit(13, "Liar", ARTIST)]
        self.web.genius_song[13] = {"response": {"song": {"url": "https://genius.com/Mira-vale-liar-lyrics",
                                                          "description": {"plain": "A song about honesty."}}}}
        self.web.genius_referents[13] = {"response": {"referents": [referent("gave in to the fire", "Temptation.")]}}

    def test_the_first_answer_is_pending_and_the_background_run_fills_the_cache(self):
        first = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual(first, {"v": SONG, "pending": list(track_media.PARTS), "clip": None, "live": None,
                                 "lyrics": None, "genius": None})
        self.assertEqual(list(track_media._queue), [SONG])
        self.assertEqual(self.web.calls, [])   # nothing was looked up while answering

        track_media.run_queued()
        saved = json.loads(track_media.cache_path(SONG).read_text(encoding="utf-8"))
        self.assertEqual(set(saved["parts"]), set(track_media.PARTS))
        self.assertTrue(all("found_at" in rec for rec in saved["parts"].values()))
        self.assertEqual(len(track_media.cache_path(SONG).stem), 20)

        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual(answer["pending"], [])
        self.assertEqual(list(track_media._queue), [])
        self.assertEqual(answer["clip"]["id"], SONG)
        self.assertEqual(answer["live"]["id"], vid("glasto"))
        self.assertEqual([ln["ru"] for ln in answer["lyrics"]["lines"]],
                         ["RU I was a liar", "RU I gave in to the fire", "RU I know I should've fought it"])
        self.assertEqual(answer["genius"], {
            "url": "https://genius.com/Mira-vale-liar-lyrics", "about": "A song about honesty.",
            "about_ru": "RU A song about honesty.",
            "notes": [{"fragment": "gave in to the fire", "line": 1, "text": "Temptation.", "ru": "RU Temptation."}]})
        json.dumps(answer)   # the route sends it as JSON

    def test_each_part_is_saved_as_soon_as_it_is_done(self):
        seen = {}

        def at_genius(url):
            if url == genius.API + "/search/song":
                seen.update(json.loads(track_media.cache_path(SONG).read_text(encoding="utf-8"))["parts"])
        self.web.on_call = at_genius
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        self.assertEqual(set(seen), {"lyrics", "clip", "live"})
        mid = track_media.plan(SONG, {"v": SONG, "parts": seen}, time.time())[0]
        self.assertEqual(mid["pending"], ["genius", "translation"])
        self.assertEqual(mid["lyrics"]["lines"][0]["text"], "I was a liar")

    def test_a_failed_part_is_null_and_tried_again_only_after_the_retry_time(self):
        self.web.genius_search = web.Failed("HTTP 503")
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertIsNone(answer["genius"])
        self.assertEqual(answer["pending"], [])
        self.assertEqual(list(track_media._queue), [])   # not again before the retry time
        self.assertTrue(answer["lyrics"]["lines"][0].get("ru"))   # the lyrics are translated all the same

        entry = track_media.read(SONG)
        entry["parts"]["genius"]["failed_at"] -= track_media.RETRY_S + 1
        track_media.write(entry)
        self.web.genius_search = {"response": {"sections": [{"hits": [genius_hit(13, "Liar", ARTIST)]}]}}
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual(answer["pending"], ["genius", "translation"])
        track_media.run_queued()
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual((answer["pending"], answer["genius"]["notes"][0]["ru"]), ([], "RU Temptation."))

    def test_a_failed_translation_leaves_no_russian_and_is_not_pending(self):
        self.web.google = web.Failed("HTTP 429")
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual(answer["pending"], [])
        self.assertFalse([ln for ln in answer["lyrics"]["lines"] if "ru" in ln])
        self.assertNotIn("ru", answer["genius"]["notes"][0])
        self.assertNotIn("about_ru", answer["genius"])

    def test_russian_lyrics_are_not_translated(self):
        self.yt.lyrics["MPLYt_liar"] = {"lyrics": [LyricLine("Я был лжецом", 1000, 2000, 1)], "source": None,
                                        "hasTimestamps": True}
        self.web.genius_search = {"response": {"sections": [{"hits": []}]}}
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual((answer["pending"], answer["lyrics"]["language"], answer["genius"]), ([], "ru", None))
        self.assertNotIn("ru", answer["lyrics"]["lines"][0])
        self.assertNotIn(translate.URL, self.web.urls())

    def test_kept_times(self):
        now = time.time()
        self.assertEqual(track_media.status(None, now), (None, True, True))
        self.assertEqual(track_media.status({"value": {"id": "x"}, "found_at": now - 29 * 86400}, now),
                         ({"id": "x"}, False, False))
        self.assertEqual(track_media.status({"value": {"id": "x"}, "found_at": now - 31 * 86400}, now),
                         ({"id": "x"}, True, False))   # refreshed in the background, the old one shown meanwhile
        self.assertEqual(track_media.status({"value": None, "found_at": now - 2 * 86400}, now), (None, False, False))
        self.assertEqual(track_media.status({"value": None, "found_at": now - 4 * 86400}, now), (None, True, True))
        self.assertEqual(track_media.status({"failed_at": now - 60}, now), (None, False, False))
        self.assertEqual(track_media.status({"failed_at": now - 31 * 60}, now), (None, True, True))

    def test_another_platforms_track_is_found_on_youtube_music_by_artist_and_title(self):
        self.yt.searches[("songs", f"{ARTIST} {TITLE}")] = [{"videoId": SONG, "title": "Liar", "resultType": "song",
                                                             "artists": [{"name": ARTIST, "id": "UC1"}]}]
        track_media.lookup("sp:4uLU6hMCjMI75M1A2tKUQC", ARTIST, TITLE, 200)
        track_media.run_queued()
        answer = track_media.lookup("sp:4uLU6hMCjMI75M1A2tKUQC", ARTIST, TITLE, 200)
        self.assertEqual((answer["v"], answer["clip"]["id"], answer["lyrics"]["source"]),
                         ("sp:4uLU6hMCjMI75M1A2tKUQC", SONG, "YouTube Music"))
        self.assertIn(("watch", SONG), self.yt.calls)

    def test_a_song_search_hit_of_another_song_is_not_taken_for_another_platforms_track(self):
        other = vid("otherSong")
        self.watch(song=other, tracks=[track("otherSong", "Kukushka", OMV)], browse_id="MPLYt_other")
        self.yt.lyrics["MPLYt_other"] = TIMED
        for n, hits in enumerate((
                [{"videoId": other, "title": "Kukushka", "resultType": "song", "artists": [{"name": ARTIST}]}],
                [{"videoId": other, "title": "Liar", "resultType": "song", "artists": [{"name": "Other Band"}]}])):
            with self.subTest(hits=hits):
                v = f"sp:track{n}"
                self.yt.searches[("songs", f"{ARTIST} {TITLE}")] = hits
                track_media.lookup(v, ARTIST, TITLE, 200)
                track_media.run_queued()
                answer = track_media.lookup(v, ARTIST, TITLE, 200)
                self.assertEqual((answer["pending"], answer["clip"], answer["lyrics"]), ([], None, None))
                self.assertNotIn(("watch", other), self.yt.calls)
                self.assertIn(lyrics.LRCLIB + "/search", self.web.urls())   # LRCLIB was asked instead

    def test_plain_lyrics_found_while_lrclib_failed_are_shown_and_tried_again_later(self):
        self.yt.lyrics["MPLYt_liar"] = {"lyrics": "I was a liar\nI gave in to the fire", "source": None,
                                        "hasTimestamps": False}
        self.web.lrclib_get = web.Failed("timed out")
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual((answer["pending"], answer["lyrics"]["timed"]), ([], False))
        self.assertEqual(list(track_media._queue), [])   # not again before the retry time

        entry = track_media.read(SONG)
        entry["parts"]["lyrics"]["failed_at"] -= track_media.RETRY_S + 1
        track_media.write(entry)
        self.web.lrclib_get = {"trackName": TITLE, "duration": 200, "syncedLyrics": LRC}
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual((answer["pending"], answer["lyrics"]["timed"]), ([], False))   # shown while looked up
        self.assertEqual(list(track_media._queue), [SONG])
        track_media.run_queued()
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual((answer["lyrics"]["source"], answer["lyrics"]["timed"]), ("LRCLIB", True))
        self.assertEqual(answer["lyrics"]["lines"][0]["ru"], "RU I was a liar")

    def test_a_save_refused_for_a_moment_is_tried_again(self):
        real, refusals = os.replace, []

        def busy(src, dst):   # Windows refuses to replace a file that another thread is reading
            if len(refusals) < 2:
                refusals.append(dst)
                raise PermissionError(13, "in use")
            real(src, dst)
        with patch.object(track_media.os, "replace", busy), patch.object(track_media, "REPLACE_GAP_S", 0):
            track_media.write({"v": SONG, "parts": {}})
        self.assertEqual(len(refusals), 2)
        self.assertEqual(track_media.read(SONG), {"v": SONG, "parts": {}})
        self.assertFalse(list(track_media.cache_dir().glob("*.tmp")))

    def test_a_cache_that_cannot_be_saved_still_answers_and_is_not_looked_up_on_every_poll(self):
        def refused(src, dst):
            raise PermissionError(13, "read-only")
        with patch.object(track_media.os, "replace", refused), patch.object(track_media, "REPLACE_GAP_S", 0):
            track_media.lookup(SONG, ARTIST, TITLE, 200)
            track_media.run_queued()
            asked = len(self.web.calls) + len(self.yt.calls)
            self.assertIn(genius.API + "/search/song", self.web.urls())   # every part was tried in that one run
            answer = track_media.lookup(SONG, ARTIST, TITLE, 200)   # the page's next poll
            self.assertEqual(list(track_media._queue), [])
            track_media.run_queued()
        self.assertEqual(answer["pending"], [])
        self.assertEqual(answer["lyrics"]["lines"][0]["ru"], "RU I was a liar")
        self.assertEqual(len(self.web.calls) + len(self.yt.calls), asked)   # nothing was looked up again
        self.assertFalse(track_media.cache_path(SONG).exists())
        self.assertFalse(list(track_media.cache_dir().glob("*.tmp")))
        track_media.save(track_media.read(SONG))   # saved once the folder takes it again
        self.assertTrue(track_media.cache_path(SONG).exists())
        self.assertEqual(track_media._unsaved, {})

    def test_half_an_emoji_does_not_stop_the_answer_from_being_saved(self):
        self.yt.lyrics["MPLYt_liar"] = {"lyrics": [LyricLine("Fire \ud83d", 1000, 2000, 1)], "source": None,
                                        "hasTimestamps": True}
        track_media.lookup(SONG, ARTIST, TITLE, 200)
        track_media.run_queued()
        self.assertTrue(track_media.cache_path(SONG).exists())
        answer = track_media.lookup(SONG, ARTIST, TITLE, 200)
        self.assertEqual((answer["pending"], answer["lyrics"]["lines"][0]["text"]), ([], "Fire ?"))
        with self.assertRaises(ValueError):   # a value that slipped through leaves no tmp file behind
            track_media.write({"v": "half", "bad": "\ud83d"})
        self.assertFalse(list(track_media.cache_dir().glob("*.tmp")))
        track_media.save({"v": "half", "bad": "\ud83d"})
        self.assertIn("half", track_media._unsaved)

    def test_names_that_could_not_be_read_are_asked_again_soon(self):
        self.yt.watch[SONG] = ConnectionError("offline")
        track_media.lookup(SONG)
        track_media.run_queued()
        parts = track_media.read(SONG)["parts"]
        self.assertTrue(all("failed_at" in parts[name] for name in ("live", "genius")), parts)

    def test_half_an_emoji_in_a_search_hit_does_not_stop_the_search(self):
        self.yt.searches[("videos", "q")] = [hit("x", "Fire \ud83d")]
        self.assertEqual(len(ytsearch.videos("q", 5)), 1)
        self.assertEqual(len(ytsearch.videos("q", 5)), 1)   # from its cache

    def test_a_request_without_names_does_not_hide_the_media_from_a_later_one_with_them(self):
        self.yt.watch.clear()
        track_media.lookup(SONG)
        track_media.run_queued()
        self.assertIsNone(track_media.lookup(SONG)["genius"])
        self.assertEqual(track_media.lookup(SONG)["pending"], [])
        self.assertIn("genius", track_media.lookup(SONG, ARTIST, TITLE, 200)["pending"])
        track_media.run_queued()
        self.assertTrue(track_media.lookup(SONG, ARTIST, TITLE, 200)["genius"])

    def test_a_stale_tmp_file_is_removed_when_the_cache_is_pruned(self):
        track_media.cache_dir().mkdir(parents=True)
        stale, fresh = (track_media.cache_dir() / f"{name}.json.1.2.tmp" for name in ("stale", "fresh"))
        for path in (stale, fresh):
            path.write_text("{", encoding="utf-8")
        os.utime(stale, (time.time() - 2 * 3600,) * 2)
        track_media.write({"v": "newest", "parts": {}})
        self.assertEqual((stale.exists(), fresh.exists()), (False, True))

    def test_the_cache_keeps_at_most_its_limit_dropping_the_oldest(self):
        with patch.object(track_media, "MAX_FILES", 3):
            for i in range(5):
                track_media.write({"v": f"track{i}", "parts": {}})
                os.utime(track_media.cache_path(f"track{i}"), (1000 + i, 1000 + i))
            track_media.write({"v": "newest", "parts": {}})
        kept = {p.name for p in track_media.cache_dir().glob("*.json")}
        self.assertEqual(kept, {track_media.cache_path(v).name for v in ("track3", "track4", "newest")})
        self.assertFalse(list(track_media.cache_dir().glob("*.tmp")))

    def test_a_broken_cache_file_is_read_as_empty(self):
        track_media.cache_dir().mkdir(parents=True)
        track_media.cache_path(SONG).write_text("{not json", encoding="utf-8")
        self.assertEqual(track_media.lookup(SONG, ARTIST, TITLE, 200)["pending"], list(track_media.PARTS))

    def test_the_queue_takes_the_most_recent_first_never_twice_and_stays_small(self):
        with patch.object(track_media, "MAX_QUEUE", 3):
            for v in ("a", "b", "a", "c", "d"):
                track_media.schedule(v, ARTIST, TITLE, None)
        self.assertEqual(list(track_media._queue), ["d", "c", "a"])

    def test_the_background_thread_does_the_work(self):
        with patch.object(track_media, "BACKGROUND", True), patch.object(track_media, "_thread", [None]) as thread:
            track_media.lookup(SONG, ARTIST, TITLE, 200)
            deadline = time.time() + 10
            while time.time() < deadline and track_media.lookup(SONG, ARTIST, TITLE, 200)["pending"]:
                time.sleep(0.05)
        with track_media._cond:   # BACKGROUND is off again: the thread ends instead of taking later tests' work
            track_media._cond.notify_all()
        thread[0].join(5)
        self.assertFalse(thread[0].is_alive())
        self.assertEqual(track_media.lookup(SONG, ARTIST, TITLE, 200)["pending"], [])
        self.assertEqual(thread[0].name, "track-media")


class RouteTests(Base):
    """GET /api/track-media through the real server.Handler on a free port."""

    def setUp(self):
        super().setUp()
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def get(self, query):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        try:
            conn.request("GET", "/api/track-media?" + query)
            response = conn.getresponse()
            return response.status, response.getheader("Content-Type"), json.loads(response.read())
        finally:
            conn.close()

    def test_the_route_answers_json_from_the_cache_and_queues_the_lookup(self):
        status, ctype, answer = self.get(f"v={SONG}&artist=Mira%20Vale&title=Liar&duration=200.5")
        self.assertEqual((status, ctype), (200, "application/json; charset=utf-8"))
        self.assertEqual((answer["v"], answer["pending"]), (SONG, list(track_media.PARTS)))
        self.assertEqual(track_media._queue[SONG], (ARTIST, TITLE, 200.5))

    def test_bad_parameters_get_400(self):
        with patch.object(track_media, "lookup") as lookup:
            for query in ("", "v=", "v=bad%20id", "v=" + "a" * 65, "v=%3Cscript%3E", "v=abc%0A",
                          f"v={SONG}&artist=" + "a" * 301, f"v={SONG}&title=" + "a" * 301,
                          f"v={SONG}&duration=abc", f"v={SONG}&duration=nan", f"v={SONG}&duration=-1"):
                with self.subTest(query=query):
                    status, _, answer = self.get(query)
                    self.assertEqual(status, 400)
                    self.assertIn("error", answer)
            lookup.assert_not_called()
            lookup.return_value = {"v": "sp:4uLU6hMCjMI75M1A2tKUQC", "pending": []}
            self.assertEqual(self.get("v=sp:4uLU6hMCjMI75M1A2tKUQC&artist=" + "a" * 300)[0], 200)
            self.assertEqual(lookup.call_args.args, ("sp:4uLU6hMCjMI75M1A2tKUQC", "a" * 300, "", None))


if __name__ == "__main__":
    unittest.main()
