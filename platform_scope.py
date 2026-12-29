"""Active platform scope (M66, the owner 2026-12-08; supersedes M50's YouTube-only default).

YouTube Music, Spotify and SoundCloud are active by default; TikTok stays opt-in.
Override with MUSIC_PLATFORMS, e.g. MUSIC_PLATFORMS=youtube or MUSIC_PLATFORMS=youtube,spotify,soundcloud,tiktok.
"""
import os

KNOWN = ('youtube', 'spotify', 'soundcloud', 'tiktok')
DEFAULT = frozenset({'youtube', 'spotify', 'soundcloud'})
VIDEO_PREFIXES = {'sp:': 'spotify', 'sc:': 'soundcloud', 'tt:': 'tiktok'}  # any other player id is YouTube


def active_platforms():
    raw = os.environ.get('MUSIC_PLATFORMS')
    if not raw:
        return DEFAULT
    chosen = {p.strip().lower() for p in raw.split(',') if p.strip()}
    return frozenset(p for p in chosen if p in KNOWN) or DEFAULT


def active(platform):
    return platform in active_platforms()


def of_video(video_id):
    """Catalog platform of a player id: sp:/sc:/tt: prefixes, otherwise YouTube."""
    video_id = video_id or ''
    return VIDEO_PREFIXES.get(video_id[:3], 'youtube')


def of_job(job):
    """Platform of a source job: Job.platform, else the NAME prefix (spotify_search, tiktok_foryou, ...)."""
    platform = getattr(job, 'platform', None)
    if platform:
        return platform
    name = getattr(job, 'NAME', '')
    for known in KNOWN:
        if name.startswith(known):
            return known
    return 'youtube'
