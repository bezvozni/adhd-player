# -*- coding: utf-8 -*-
"""Source: Spotify search with Spotify's own year filter (his account, Premium). See platform_search.py."""
NAME = "spotify_search"


def step(con):
    from .platform_search import spotify_step
    return spotify_step(con)
