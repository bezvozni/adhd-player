# -*- coding: utf-8 -*-
"""Rules read from a title and artist names alone: no database, no network.

They keep out what the listener does not want while working: anything released earlier (classical pieces, covers,
reissues), singing, content-farm "music for work", and lulling lofi/chill. The weighed criteria (modernity, vocal
distraction) are rules/modernity.py and rules/vocal.py; these are their cheap, decisive title signals.
"""
import re

# A classical piece or a cover counts as "released earlier" whatever the recording year.
CLASSICAL = re.compile(
    r"\b(BWV|HWV|RV|K\.\s?\d+|KV\s?\d+|Op\.\s?\d+|Hob\.\s?\w+|Sonata (No|in)|Concerto (No|in)|Symphony No|Gymnopédie|"
    r"Bach|Mozart|Beethoven|Chopin|Debussy|Satie|Vivaldi|Handel|Händel|Haydn|Schubert|Schumann|Liszt|Brahms|"
    r"Tchaikovsky|Rachmaninoff|Ravel|Dvořák|Dvorak|Grieg|Mendelssohn|Pachelbel|Albinoni|Puccini|Verdi|Wagner|Mahler|"
    r"Elgar|Fauré|Saint-Saëns|Bartók|Prokofiev|Stravinsky|Shostakovich|Rimsky|Mussorgsky|Paganini|Scarlatti|Telemann|"
    r"Purcell|Monteverdi)\b", re.I)
COVER = re.compile(r"\b(cover|piano version|acoustic version|string quartet|tribute|rendition|arr\.|reimagined|remake)", re.I)
FEAT = re.compile(r"\b(feat\.?|ft\.|featuring|vocal)", re.I)   # a featured singer
# A version suffix in brackets: "(2011 Remaster)", "[Official Video]", "(Radio Edit)" — removed to compare titles.
VARIANT = re.compile(r"\s*[\(\[][^)\]]*(remaster|version|edit|mix|live|mono|stereo|deluxe|anniversary|reissue|official|video|audio|visuali[sz]er|lyric)[^)\]]*[\)\]]", re.I)
NO_VOCALS_TITLE = re.compile(r"instrumental|no vocals?|without vocals|without words|без слов|без слів|без вокала", re.I)

# 2026-10-24 (the tracks were poor): content farms that mass-produce background music under "for work / coding / study"
# names pass year/vocal/energy checks, so artists like these are out by name …
FARM = re.compile(r"\b(coding|code|coder|programming|programmer|study|studying|lo-?fi|focus|ai|bootcamp|brain|"
                  r"frequenc\w*|background|music for|productivity|concentration|work music|relax\w*|sleep\w*|meditat\w*|"
                  r"healing|chill\w*|calm|ambient music|instrumental music|music lab|music hq|playlist|beats for|"
                  r"binaural|hz|asmr|zen|spa|yoga|motivation|motivational|gaming music|workout music|karaoke\w*|no/vox)\b", re.I)
# … only official releases (label/distributor "songs" and official videos), never user-uploaded videos.
OFFICIAL = ("MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV")

# Lofi and chill are background music, not driving music: lulling words in a title or playlist name.
CALM_TITLE = re.compile(r"\b(lo-?fi|chill\w*|relax\w*|sleep\w*|calm\w*|study|studying|piano|jazz\w*|coffee|cafe|café|"
                        r"ambient|meditat\w*|spa|peaceful|soft|cozy|rain|rainy|acoustic|bossa|lounge|healing|yoga)\b", re.I)

# Reissue words: an earlier release put out again. The one pattern for this check, rules/modernity.py and
# music.pool_ready (modernity.REWORK is another rule: rework words that only lower the modernity score).
REISSUE = re.compile(r"\b(remaster\w*|anniversary|re-?recorded|redux|reissue)\b", re.I)
# any "(in style of X)" re-arranges an older song: "HALLOWEEN THEME (in style of DOOM)", "SONNE (in style of DOOM)"
# = Rammstein 2001 (25.10): released earlier, so out. "E1M1"-style names are old game themes.
IN_STYLE_OF = re.compile(r"\bin (the )?style of\b|\bE\d+M\d+\b", re.I)


def title_rules_fail(title, arts=""):
    """Title-only rules applied to the REAL title shown to the listener (the pool may hold a shorter title)."""
    title = title or ""
    return bool(REISSUE.search(title) or COVER.search(title) or CLASSICAL.search(f"{title} {arts}")
                or FEAT.search(title) or CALM_TITLE.search(f"{title} {arts}") or IN_STYLE_OF.search(title))
