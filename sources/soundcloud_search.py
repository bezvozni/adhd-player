# -*- coding: utf-8 -*-
"""Source: SoundCloud search, 2–10 min tracks (his account for likes / history). See platform_search.py."""
NAME = "soundcloud_search"


def step(con):
    from .platform_search import soundcloud_step
    return soundcloud_step(con)
