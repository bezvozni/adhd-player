# -*- coding: utf-8 -*-
"""The track's music video ("clip") and a live performance ("live") on YouTube, embeddable in the player page.

clip: the song itself when YouTube Music calls it the official music video (MUSIC_VIDEO_TYPE_OMV), else its video
      counterpart, else the best video search hit: song title and artist named, no lyric/audio/live/cover/remix...,
      and uploaded by the artist (their channel or VEVO), else marked official: anyone else's upload of the song is
      too often a fan edit (war footage, a film cut, subtitles) or a cover to show as the song's video.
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
CLIP_SKIP = ("lyric", "lyrics", "audio", "visualizer", "visualiser", "live", "concert", "cover", "karaoke",
             "reaction", "slowed", "sped up", "nightcore", "8d", "instrumental", "remix",
             "текст", "кавер", "караоке", "минус", "концерт", "реакция", "разбор", "урок")
LIVE_MARKS = ("live", "concert", "festival", "session", "sessions", "unplugged", "tour", "tiny desk", "kexp",
              "glastonbury", "coachella", "fancam", "концерт", "выступление", "квартирник", "живой звук")
LIVE_SKIP = ("lyric", "lyrics", "cover", "karaoke", "reaction", "tutorial", "remix",
             "текст", "кавер", "караоке", "реакция", "разбор", "урок", "tribute", "трибьют")


def clip(song_id, artist, title, watch):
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
                hits = ytsearch.videos(f"{artist} {title}", SEARCH_N)
            except Exception as e:
                errors.append(e)
                hits = []
            scored = [(clip_score(h, artist, title), i, h) for i, h in enumerate(hits) if isinstance(h, dict)]
            for score, _, hit in sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1])):
                yield hit

    return first_embeddable(candidates(), errors)


def clip_score(hit, artist, title):
    """How good a search hit is as the music video (0: not one)."""
    name = hit.get("title") or ""
    if hit.get("videoType") == ATV or not match.contains(name, title):
        return 0
    if not (match.any_artist_in(name, artist) or match.any_artist_in(music.names(hit), artist)):
        return 0
    rest = match.without(name, title, artist, *match.artist_names(artist))
    if match.has_word(rest, CLIP_SKIP):
        return 0
    own = own_channel(hit, artist)
    if not (own or match.has_word(rest, ("official",))):   # another artist's official video is their cover
        return 0
    score = 1 + 4 * own + 2 * (own and hit.get("videoType") == OMV)   # the artist's own upload beats a re-upload
    if match.has_word(rest, ("official music video",)):
        score += 3
    elif match.has_word(rest, ("official video",)):
        score += 2
    return score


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
    if not (match.any_artist_in(name, artist) or match.any_artist_in(music.names(hit), artist)):
        return False
    rest = match.without(name, title, artist, *match.artist_names(artist))
    return match.has_word(rest, LIVE_MARKS) and not match.has_word(rest, LIVE_SKIP)


def own_channel(hit, artist):
    """Was the video uploaded by one of the track's artists: their channel's name, or their VEVO channel?"""
    channel = music.names(hit)
    if match.any_artist_in(channel, artist):
        return True
    joined = match.loose(channel).replace(" ", "")
    return any(joined == match.loose(name).replace(" ", "") + "vevo" for name in [artist, *match.artist_names(artist)])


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
    status = (music.anon().get_song(video_id) or {}).get("playabilityStatus") or {}
    return status.get("status") == "OK" and status.get("playableInEmbed") is True
