# -*- coding: utf-8 -*-
"""The track's music video ("clip") and a live performance ("live") on YouTube, embeddable in the player page.

clip: the song itself when YouTube Music calls it the official music video (MUSIC_VIDEO_TYPE_OMV), else its video
      counterpart (the logged-out client named none for any song tried in December 2026, so in practice the search
      below does the work), else the best hit of a video search for "artist title official music video": song title
      and artist named, no lyric/audio/live/cover/remix/teaser/full album..., not much longer than the song, and
      uploaded by the artist (their channel or VEVO).
      Another channel's upload counts only when its title is nothing but the artist, the song and "official video":
      the rest is too often a fan edit (war footage, a film cut, subtitles) or another performer's cover.
live: a video search hit for "artist title live" that names the song, the artist and a live marker (concert,
      festival, session, Tiny Desk...), preferring ones shorter than LIVE_MAX_RATIO × the song, then the artist's own.
Every chosen video must play inside another page (get_song: status OK and playableInEmbed); at most MAX_CHECKS
videos are checked per part. A video chosen after a better candidate could not be had or checked is kept for now
and looked for again later (http.Partial). Searches go through ytsearch (its cache), YouTube Music calls through
music.anon().
"""
import re

import music
import ytsearch

from . import http, match

OMV, ATV = "MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_ATV"
MAX_CHECKS = 4
SEARCH_N = 10
LIVE_MAX_RATIO = 3
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
CLIP_MAX_RATIO = 3
CLIP_SKIP = ("lyric", "lyrics", "audio", "visualizer", "visualiser", "live", "concert", "cover", "karaoke",
             "reaction", "slowed", "sped up", "nightcore", "8d", "instrumental", "remix", "album", "teaser", "trailer",
             "making of", "behind the scenes", "dance practice",
             "текст", "кавер", "караоке", "минус", "концерт", "реакция", "разбор", "урок", "альбом", "тизер", "трейлер")
LIVE_MARKS = ("live", "concert", "festival", "session", "sessions", "unplugged", "tour", "tiny desk", "kexp",
              "glastonbury", "coachella", "fancam", "концерт", "выступление", "квартирник", "живой звук")
LIVE_SKIP = ("lyric", "lyrics", "audio", "visualizer", "visualiser", "cover", "karaoke", "reaction", "tutorial", "remix",
             "текст", "кавер", "караоке", "реакция", "разбор", "урок", "tribute", "трибьют")
OFFICIAL = ("official music video", "official video", "official mv", "официальный клип", "официальное видео",
            "премьера клипа")
PLAIN = {"hd", "hq", "uhd", "4k", "8k", "fps", "50fps", "60fps", "remaster", "remastered", "video", "clip", "клип",
         "the", "by", "feat", "ft"}   # words that may stand beside "official video" in a re-upload's title
CHANNEL_TAIL = {"topic", "official", "vevo", "music", "band", "channel", "официальный", "официальная",
                "официально", "канал"}   # words a channel adds to the artist's name


def clip(song_id, artist, title, watch, duration=None):
    """{"id", "title", "channel"} of the music video, None when there is none. Raises when none was found and a
    call failed, and http.Partial holding a search hit found after the official video could not be had or checked."""
    errors = []

    def candidates():
        if song_id:
            try:
                tracks = (watch() or {}).get("tracks") or []
            except Exception as e:
                errors.append(e)
                tracks = []
            track = tracks[0] if tracks and isinstance(tracks[0], dict) else {}
            counterpart = track.get("counterpart")
            if track.get("videoType") == OMV:
                yield track
            elif isinstance(counterpart, dict) and counterpart.get("videoType") == OMV:
                yield counterpart
        if artist and title:
            try:
                hits = ytsearch.videos(f"{artist} {title} official music video", SEARCH_N)
            except Exception as e:
                errors.append(e)
                hits = []
            scored = [(clip_score(h, artist, title), i, h) for i, h in enumerate(hits)
                      if isinstance(h, dict) and (not duration or _shorter(h, CLIP_MAX_RATIO * duration))]
            for score, _, hit in sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1])):
                yield hit

    return first_embeddable(candidates(), errors)


def clip_score(hit, artist, title):
    """How good a search hit is as the music video (0: not one)."""
    name = hit.get("title") or ""
    if hit.get("videoType") == ATV or not match.contains(name, title):
        return 0
    own = own_channel(hit, artist)
    if not own and not names_artist(name, title, artist):
        return 0
    rest = match.without(name, title, *match.name_forms(artist))
    if match.has_word(rest, CLIP_SKIP):
        return 0
    official = next((o for o in OFFICIAL if match.has_word(rest, (o,))), None)
    if not own and not (official and _only_plain(match.without(rest, official))):
        return 0
    # The artist's own upload beats a re-upload.
    return 1 + 4 * own + 2 * (own and hit.get("videoType") == OMV) + (
        3 if official == "official music video" else 2 if official else 0)


def _only_plain(rest):
    return all(word in PLAIN or word.isdigit() for word in rest.split())


def names_artist(name, title, artist):
    """Does the video's title name the artist beside the song's title? "Killer Queen" alone does not name Queen."""
    return match.any_artist_in(match.without(name, title), artist)


def live(song_id, artist, title, duration, exclude=()):
    """{"id", "title", "channel"} of a live performance of the song, None when there is none."""
    if not (artist and title):
        return None
    hits = ytsearch.videos(f"{artist} {title} live", SEARCH_N)
    good = [h for h in hits if isinstance(h, dict) and live_ok(h, artist, title)]
    good.sort(key=lambda h: (bool(duration) and not _shorter(h, LIVE_MAX_RATIO * duration),
                             not own_channel(h, artist)))
    return first_embeddable(good, [], seen={song_id, *exclude})


def live_ok(hit, artist, title):
    name = hit.get("title") or ""
    if not match.contains(name, title):
        return False
    if not own_channel(hit, artist) and not names_artist(name, title, artist):
        return False
    rest = match.without(name, title, *match.name_forms(artist))
    return match.has_word(rest, LIVE_MARKS) and not match.has_word(rest, LIVE_SKIP)


def own_channel(hit, artist):
    """Was the video uploaded by one of the track's artists: a channel named exactly as they are, but for a leading
    "The" and a tail such as "Official", "VEVO" or "- Topic"? "Muse Brasil" is a fan channel."""
    def joined(words):
        return "".join(words[1:] if len(words) > 1 and words[0] == "the" else words)
    wanted = {joined(match.loose(name).split()) for name in [artist, *match.artist_names(artist)]} - {""}
    for uploader in hit.get("artists") or []:
        words = match.loose(uploader.get("name") if isinstance(uploader, dict) else "").split()
        while words:
            channel = joined(words)
            if channel in wanted or channel.removesuffix("vevo") in wanted:
                return True
            if words[-1] not in CHANNEL_TAIL:
                break
            words = words[:-1]
    return False


def _shorter(hit, limit):
    seconds = hit.get("duration_seconds")
    return not isinstance(seconds, (int, float)) or seconds < limit


def first_embeddable(candidates, errors, seen=()):
    """The first candidate that plays inside another page, as {"id", "title", "channel"}; at most MAX_CHECKS checks.
    errors holds what failed so far; one that came before the chosen video makes it a Partial (a better one may exist),
    and with no video found the first error is raised."""
    seen, checks = set(seen), 0
    for hit in candidates:
        vid = hit.get("videoId") or ""
        if not VIDEO_ID.fullmatch(vid) or vid in seen:
            continue
        seen.add(vid)
        if checks >= MAX_CHECKS:
            break
        checks += 1
        try:
            ok = embeddable(vid)
        except Exception as e:
            errors.append(e)
            continue
        if ok:
            found = {"id": vid, "title": hit.get("title") or "", "channel": music.names(hit)}
            if errors:
                raise http.Partial(found, errors[0])
            return found
    if errors:
        raise http.Failed(f"video lookup: {errors[0]}")
    return None


def embeddable(video_id):
    """May the video play inside another page? Raises when YouTube gave no answer about the video itself: none at all,
    or "sign in to confirm you're not a bot", which it asks of a busy address for a while."""
    playability = (music.anon().get_song(video_id) or {}).get("playabilityStatus") or {}
    status = playability.get("status")
    if not status or (status == "LOGIN_REQUIRED" and not match.has_word(playability.get("reason"), ("age", "private"))):
        raise http.Failed(f"playability of {video_id}: {status} {str(playability.get('reason') or '')[:80]}")
    return status == "OK" and playability.get("playableInEmbed") is True
