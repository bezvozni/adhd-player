"""Docs that state a value of the code state the value the code has (#196).

Each check reads a statement from a doc or a docstring and compares it with the code, so the doc fails here when the
code moves on without it: the platforms on by default (README, dev/SPEC.md 7.1), the archive's concurrency values
(dev/recommendation-archive.md) and the singer threshold in rules/evidence.singer's docstring.
"""
import re
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import catalog
import music
import platform_scope
from rules import evidence
from tests.paths import ROOT

NAMES = {'youtube': 'YouTube Music', 'spotify': 'Spotify', 'soundcloud': 'SoundCloud', 'tiktok': 'TikTok'}
PLATFORM = '|'.join(NAMES.values())
ON_BY_DEFAULT = re.compile(rf"((?:{PLATFORM})(?:(?:, | and )(?:{PLATFORM}))*) (?:is|are) on by default")
OPT_IN = re.compile(rf"((?:{PLATFORM})(?:(?:, | and )(?:{PLATFORM}))*) (?:is|are) opt-in")


def read(path):
    return (ROOT / path).read_text(encoding='utf-8')


def between(text, start, end):
    """The part of text from the line that starts with `start` up to the next line that starts with `end`."""
    match = re.search(rf"^{re.escape(start)}.*?(?=^{re.escape(end)}|\Z)", text, re.M | re.S)
    if not match:
        raise AssertionError(f"no part starting with {start!r}")
    return ' '.join(match.group(0).split())


def platforms(clause):
    return {key for key, name in NAMES.items() if name in re.split(r", | and ", clause)}


class PlatformDefaultTests(unittest.TestCase):
    """README's Sources paragraph and SPEC 7.1 name the platforms platform_scope turns on without MUSIC_PLATFORMS."""

    def check(self, where, text):
        on = ON_BY_DEFAULT.search(text)
        self.assertIsNotNone(on, f"{where} does not say which platforms are on by default")
        self.assertEqual(platforms(on.group(1)), set(platform_scope.DEFAULT), where)
        opt_in = set().union(*(platforms(m.group(1)) for m in OPT_IN.finditer(text)))
        self.assertEqual(opt_in, set(platform_scope.KNOWN) - set(platform_scope.DEFAULT), where)

    def test_readme_sources_paragraph(self):
        self.check('README Sources', between(read('README.md'), '- **Sources.**', '- **'))

    def test_spec_platform_scope(self):
        self.check('SPEC 7.1', between(read('dev/SPEC.md'), '### 7.1 ', '### '))


class ArchiveRunbookTests(unittest.TestCase):
    """The runbook's current concurrency values are lines of recommendation_archive.py as it is now."""

    WANTED = {'MIN_ARCHIVE_WORKERS', 'DEFAULT_ARCHIVE_WORKERS', 'MAX_ARCHIVE_WORKERS', 'DEFAULT_INFLIGHT_BUDGET',
              'UPLOAD_MIN_INTERVAL', '_DECODE_SEM'}

    def test_current_values_are_the_code(self):
        section = re.search(r"^## Current concurrency values.*?```\n(.*?)```", read('dev/recommendation-archive.md'),
                            re.M | re.S)
        self.assertIsNotNone(section, 'dev/recommendation-archive.md has no "Current concurrency values" block')
        quoted = [line.strip() for line in section.group(1).splitlines() if line.strip()]
        code = {line.strip() for line in read('recommendation_archive.py').splitlines()}
        self.assertEqual([line for line in quoted if line not in code], [], 'these lines are not in the code')
        self.assertLessEqual(self.WANTED, {line.split('=')[0].strip() for line in quoted})


class SingerDocstringTests(unittest.TestCase):
    """rules/evidence.singer's docstring states the share of lyric songs at which singer() marks an artist."""

    def singer(self, sung, listed):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        con.execute('create table artists(artist_id text primary key, name text, top_checked integer, '
                    'top_sung integer, singer integer, checked_at text, source text, heard_n integer)')
        page = {'songs': {'results': [{'videoId': f'v{i}'} for i in range(listed)]}}
        with patch.object(music, 'anon', return_value=SimpleNamespace(get_artist=lambda aid: page)), \
                patch.object(music, 'retry', side_effect=lambda call, *a, **k: call(*a, **k)), \
                patch.object(evidence, 'lyrics_chars', side_effect=lambda vid: 100 if int(vid[1:]) < sung else 0), \
                patch.object(catalog, 'capture_youtube_detail'):
            return evidence.singer(con, {'id': 'artist', 'name': 'Artist'})

    def test_threshold_in_the_docstring_is_the_one_applied(self):
        stated = re.search(r"(\d+)\+ of the top ARTIST_TOP songs", evidence.singer.__doc__)
        self.assertIsNotNone(stated, 'the docstring no longer states the threshold')
        n = int(stated.group(1))
        self.assertTrue(self.singer(n, evidence.ARTIST_TOP), f'{n} of {evidence.ARTIST_TOP} songs with lyrics')
        self.assertFalse(self.singer(n - 1, evidence.ARTIST_TOP), f'{n - 1} of {evidence.ARTIST_TOP} songs with lyrics')

    def test_short_pages_need_every_song_sung(self):
        self.assertIn('every song when the page lists only one or two', ' '.join(evidence.singer.__doc__.split()))
        self.assertTrue(self.singer(2, 2))
        self.assertFalse(self.singer(1, 2))


if __name__ == '__main__':
    unittest.main()
