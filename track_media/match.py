# -*- coding: utf-8 -*-
"""Text matching shared by the finders: one normal form for titles and names, and "contains as whole words".

normalise("Bad Guy (feat. Justin Bieber) - Remastered 2019") == "bad guy"
loose("Artist - Song [Official Video]") == "artist song official video"   (keeps every word, for markers)
"""
import re
import unicodedata

FEAT_BRACKETS = re.compile(r"[(\[]\s*(feat|ft|featuring|with)\b\.?[^)\]]*[)\]]", re.IGNORECASE)
FEAT_TAIL = re.compile(r"\s(feat|ft|featuring)\.?\s.*$", re.IGNORECASE)
SQUARE = re.compile(r"\[[^\]]*\]")
REMASTER = re.compile(r"\s+-\s+.*\bremaster.*$|\(\s*(\d{4}\s+)?remaster[^)]*\)", re.IGNORECASE)
APOSTROPHE = re.compile(r"['\u2019\u2018`]")
LEADING_THE = re.compile(r"^\s*the\s+(?=\S)", re.IGNORECASE)
EDIT = re.compile(r"[(\[]\s*(radio edit|single version|album version|mono|stereo)\b[^)\]]*[)\]]|"
                  r"\s+-\s+(radio edit|single version|album version)\s*$", re.IGNORECASE)
SEPARATOR = re.compile(r"\s[-\u2013\u2014]+\s|[|:/()\[\]\"\u00ab\u00bb\u201c\u201d]")   # what stands between a title's parts
NOT_WORD = re.compile(r"[\W_]+")


def loose(text):
    """Lower case without accents, apostrophes, punctuation and extra spaces; every word kept."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold().replace("&", " and "))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return NOT_WORD.sub(" ", APOSTROPHE.sub("", text)).strip()


def normalise(text):
    """loose() without "(feat. ...)", "[...]" and " - Remastered ...": the comparable core of a title or name."""
    text = str(text or "")
    for pattern in (FEAT_BRACKETS, EDIT, SQUARE, REMASTER, FEAT_TAIL):
        text = pattern.sub(" ", text)
    return loose(text)


def contains(haystack, needle):
    """Does the haystack hold the needle's normal form as whole words?"""
    need = normalise(needle)
    return bool(need) and f" {need} " in f" {loose(haystack)} "


def without(haystack, *needles):
    """loose(haystack) with the first whole-word occurrence of each needle's normal form taken out."""
    rest = f" {loose(haystack)} "
    for needle in needles:
        need = normalise(needle)
        if need:
            rest = rest.replace(f" {need} ", " ", 1)
    return rest.strip()


def has_word(text, words):
    """Is one of the words (or phrases) in the loose text?"""
    padded = f" {loose(text)} "
    return any(f" {loose(w)} " in padded for w in words)


def artist_names(artists):
    """"A, B & C" -> ["A", "B", "C"]: the separate names of a track's artists string."""
    parts = re.split(r",|&|\bfeat\.?\s|\bft\.?\s", str(artists or ""), flags=re.IGNORECASE)
    return [p.strip() for p in parts if normalise(p)]


def short_names(artists):
    """The names that begin with "The", without it: "The Cranberries" -> ["Cranberries"]."""
    names = [artists, *artist_names(artists)]
    return list(dict.fromkeys(short for name in names if (short := LEADING_THE.sub("", str(name or ""))) != name))


def name_forms(artists):
    """The whole artists string, each name in it and their short_names(), each once."""
    return list(dict.fromkeys([str(artists or ""), *artist_names(artists), *short_names(artists)]))


def parts(text):
    """The loose() parts of a title: "Queen - Killer Queen (Live)" -> ["queen", "killer queen", "live"]."""
    return [part for part in map(loose, SEPARATOR.split(str(text or ""))) if part]


def any_artist_in(text, artists):
    """Is one of the track's artists (or the whole artists string) named in text (a title, a channel)? A name without
    its "The" counts only as a part of its own: "Cranberries - Zombie", but not "Warren Haynes Band" for The Band."""
    if any(contains(text, name) for name in [artists, *artist_names(artists)]):
        return True
    return bool({loose(name) for name in short_names(artists)} & set(parts(text)))
