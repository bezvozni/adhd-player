"""M50 (The owner 2026-12-02, D-133): "мы уходим и забываем пока про другие источники кроме мьюзик".

The player works with YouTube Music only for now. Spotify, SoundCloud and TikTok are shelved, not deleted:
their history, likes, metadata and code stay intact, but no background source, account sync, download or
platform feedback contacts them. To revive one, set MUSIC_PLATFORMS, e.g. MUSIC_PLATFORMS=youtube,soundcloud.
"""
import os

KNOWN = ('youtube', 'spotify', 'soundcloud', 'tiktok')
DEFAULT = frozenset({'youtube'})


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
    return {'sp:': 'spotify', 'sc:': 'soundcloud', 'tt:': 'tiktok'}.get(video_id[:3], 'youtube')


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
