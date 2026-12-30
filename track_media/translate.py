# -*- coding: utf-8 -*-
"""Russian translations of a track's lyric lines, Genius notes and description.

They come from Google Translate's keyless web endpoint (translate.googleapis.com/translate_a/single, client=gtx).
It is unofficial: no key and no contract, so it may change its answer or refuse; a failure only leaves the text
untranslated, and the lookup is tried again later. Lines go joined by "\n" in requests whose URL stays under
MAX_URL characters; a chunk that comes back with another number of lines is asked again in halves, at most MAX_SPLITS
requests more, and the lines still unmatched then stay untranslated.
Text that Google finds to be Russian already is not translated.
"""
import re
from urllib.parse import quote_plus

from . import http

URL = "https://translate.googleapis.com/translate_a/single"
PARAMS = {"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t"}
MAX_URL = 6000
MAX_SPLITS = 20
SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def texts_of(lyrics, genius):
    """(lyric lines, note texts, description) that a track's translation covers; Russian lyrics are left out."""
    lines = [line["text"] for line in lyrics["lines"]] if lyrics and lyrics.get("language") != "ru" else []
    notes = [note["text"] for note in genius.get("notes") or []] if genius else []
    return lines, notes, (genius.get("about") or "") if genius else ""


def for_track(lines, notes, about):
    """{"lines": [...], "notes": [...], "about": "..."}: the Russian of each, for what was not Russian already.
    Raises http.Partial with it when some texts were left untranslated ("")."""
    out = {}
    if lines:
        ru = to_russian(lines)
        if ru:
            out["lines"] = ru
    extra = notes + ([about] if about else [])
    if extra:
        ru = to_russian(extra)
        if ru:
            out["notes"] = ru[:len(notes)]
            if about:
                out["about"] = ru[len(notes)]
    if "" in [*out.get("lines", []), *out.get("notes", []), out.get("about")]:
        raise http.Partial(out, "some lines came back joined")
    return out


def to_russian(texts):
    """[text] -> [Russian text], same order; None when Google finds the text Russian already. Raises on failure.
    A text may hold several lines (paragraphs of a note); each keeps its line breaks."""
    pieces, layout = [], []   # layout: per text, per line, the indexes of its pieces (a long line is cut in pieces)
    for text in texts:
        lines = []
        for line in str(text).split("\n"):
            parts = _cut(line.strip()) if line.strip() else []
            lines.append(list(range(len(pieces), len(pieces) + len(parts))))
            pieces.extend(parts)
        layout.append(lines)
    done, spare = [], [MAX_SPLITS]
    for n, chunk in enumerate(_chunks(pieces)):
        ru = _chunk(chunk, spare, first=n == 0)
        if ru is None:
            return None
        done.extend(ru)
    return ["" if any(done[i] is None for line in lines for i in line) else
            "\n".join(" ".join(done[i] for i in line) for line in lines) for lines in layout]


def _chunk(lines, spare, first=False):
    """The Russian of each line, None for a line left untranslated; None for all when the text is Russian already.
    spare: [requests that may still go into halving], shared by all chunks."""
    text, language = _ask("\n".join(lines))
    if first and language == "ru":
        return None
    out = text.split("\n")
    if len(out) != len(lines):
        if len(lines) == 1:
            return [text.replace("\n", " ").strip()]
        if spare[0] < 2:
            return [None] * len(lines)
        spare[0] -= 2
        half = len(lines) // 2
        return _chunk(lines[:half], spare) + _chunk(lines[half:], spare)
    return [line.strip() for line in out]


def _ask(text):
    """(translated text, detected source language) for one request."""
    data = http.get_json(URL, dict(PARAMS, q=text), timeout=15)
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise http.Failed("translation: unexpected answer")
    translated = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and isinstance(seg[0], str))
    if text.strip() and not translated.strip():
        raise http.Failed("translation: empty answer")
    language = data[2] if len(data) > 2 and isinstance(data[2], str) else ""
    return translated, language


def _room():
    return MAX_URL - len(http.url_with(URL, PARAMS)) - len("&q=")


def _size(text):
    return len(quote_plus(text))


def _chunks(pieces):
    chunk, size = [], 0
    for piece in pieces:
        add = _size(piece) + (_size("\n") if chunk else 0)
        if chunk and size + add > _room():
            yield chunk
            chunk, size = [], 0
            add = _size(piece)
        chunk.append(piece)
        size += add
    if chunk:
        yield chunk


def _cut(line):
    """A line too long for one request, cut at sentence ends, else at spaces, else anywhere."""
    if _size(line) <= _room():
        return [line]
    parts, current = [], ""
    for unit in _units(line):
        joined = f"{current} {unit}" if current else unit
        if current and _size(joined) > _room():
            parts.append(current)
            joined = unit
        current = joined
    return parts + ([current] if current else [])


def _units(line):
    for sentence in SENTENCE_END.split(line):
        if _size(sentence) <= _room():
            yield sentence
            continue
        for word in sentence.split():
            while _size(word) > _room():
                cut = len(word) // 2
                while _size(word[:cut]) > _room():
                    cut //= 2
                yield word[:cut]
                word = word[cut:]
            yield word
