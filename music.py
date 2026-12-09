# -*- coding: utf-8 -*-
"""music — the owner's work playlist: modern (2022+) tracks without vocals from user playlists found by YT Music search.

How it works (2026-10-23):
  * background `worker` (autostart, hidden) — every 3 h takes all tracks of user playlists
    found by YT Music search (QUERIES), keeps tracks first released 2022+ without lyrics/feat./known singers/mid-clip
    singing and puts them into the growing `pool`; all the time it listens to every pool track IN FULL (Demucs):
    a clean one is appended to the playlist right away, one with singing is dropped (and removed from the playlist);
    solo artists heard singing are remembered;
  * `update` ("обнови плейлист") — instant: the playlist becomes the whole ready pool (heard in full and clean,
    never skipped with Alt+X), newest first;
  * Alt+X / Alt+C hotkeys -> dislike.py (skip + remove + 👎 + remember / 👍).
Other commands: `run` (one-shot: collect → check → replace playlist), `run --dry`, `prepare` (= one pool refresh),
`read`, `whoami`, `login` (open the dedicated Firefox profile so the owner can sign in once).
Account: cookies of browser/firefox-profile read in memory; nothing secret is written or printed.
Check results are cached in cache/music.sqlite, so later runs only check new tracks.
"""
import argparse, json, os, re, sqlite3, sys, threading, time, warnings

warnings.filterwarnings("ignore")
if sys.stdout:  # None under pythonw (hidden worker)
    sys.stdout.reconfigure(encoding="utf-8")
from ytmusicapi import YTMusic  # noqa: E402

import desktop  # noqa: E402  everything OS-specific: keys, volume, window, autostart, process flags
import voice_audio  # noqa: E402  listening to a whole track (PANNs)

HERE = os.path.dirname(os.path.abspath(__file__))
# MUSIC_TOOLS: the Windows .exe points this at the tools it unpacked (ffmpeg); a checkout keeps the
# shared tools folder next to the workspace.
TOOLS = os.environ.get("MUSIC_TOOLS") or os.path.abspath(os.path.join(HERE, "..", "..", "tools"))
PROFILE = os.path.join(HERE, "browser", "firefox-profile")
STATE = os.path.join(HERE, "auth", "state.json")
DB = os.path.join(HERE, "cache", "music.sqlite")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"

MODERN_FROM = 2022            # The owner: modern = earliest known release 2022+; any earlier evidence -> out
# Any lyrics text on YT Music = vocals.
WORKERS = 12

# Title rules live in rules/titles.py; music.title_rules_fail stays for the selection code in player.py.
from rules.titles import (CALM_TITLE, CLASSICAL, COVER, FARM, FEAT, NO_VOCALS_TITLE, OFFICIAL,  # noqa: E402
                          VARIANT, title_rules_fail)  # noqa: F401  (player.py and sources/* read these from music)

_local, _lock = threading.local(), threading.Lock()
NO_WINDOW = desktop.NO_WINDOW  # hidden worker: ffmpeg must not flash console windows
desktop.hide_child_consoles()


def log(*a):
    line = " ".join(str(x) for x in a)
    if sys.stderr and getattr(sys.stderr, "isatty", lambda: False)():  # a console: show it
        print(time.strftime("%H:%M:%S"), line, file=sys.stderr, flush=True)
    else:  # hidden (pythonw, however started): the worker and hotkeys write here
        with open(os.path.join(HERE, "cache", "worker.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


# ---------------- account ----------------

def account():
    import accounts   # the exe's own sign-in window (state/accounts/cookies.json), else the music Firefox profile
    ck = accounts.jar("youtube.com")
    if not any(c.name == "SAPISID" and c.value for c in ck):
        sys.exit("error: not signed in to YouTube Music — tray menu -> Войти в YouTube Music (or `music.py login`)")
    return YTMusic(auth={"cookie": "; ".join(f"{c.name}={c.value}" for c in ck),
                         "authorization": "SAPISIDHASH -",  # marks browser auth; ytmusicapi computes the hash itself
                         "x-goog-authuser": "0", "origin": "https://music.youtube.com", "user-agent": UA,
                         "accept": "*/*", "content-type": "application/json"}, language="en")


def api():
    """Per-thread logged-in client; made anew after the exe saves a new sign-in."""
    try:
        signed = os.path.getmtime(os.path.join(HERE, "state", "accounts", "cookies.json"))
    except OSError:
        signed = 0.0
    if not hasattr(_local, "y") or getattr(_local, "signed", None) != signed:
        _local.y = account()
        _local.signed = signed
    return _local.y


def report_play(vid):
    """The owner 25.10: every platform must know what he listens to, or its recommendations drift away.
    A track that really started in the own player goes to his YouTube Music history (official playback ping)."""
    try:
        yt = api()
        r = yt.add_history_item(yt.get_song(vid))
        ok = getattr(r, "status_code", 0) in (200, 204)
        log(f"history: YT Music {'ok' if ok else 'status ' + str(getattr(r, 'status_code', '?'))} {vid}")
        return ok
    except Exception as e:
        log(f"history: YT Music failed {vid} {str(e)[:120]}")
        return False


def anon():
    """Logged-out client: some public calls (get_song, related playlists) fail under the browser session."""
    if not hasattr(_local, "anon"):
        _local.anon = YTMusic(language="en")
    return _local.anon


def login():
    os.makedirs(PROFILE, exist_ok=True)
    if not desktop.open_signin("https://music.youtube.com", PROFILE, fallback=False):
        sys.exit("error: Firefox not found")
    print("Firefox opened on music.youtube.com — sign in once, then close it.")


def target():
    """The YT Music playlist was deleted 2026-10-24 (own player instead); kept as '' so sources can skip 'our playlist'."""
    try:
        return json.load(open(STATE, encoding="utf-8")).get("playlist", "")
    except (OSError, ValueError):
        return ""

def retry(fn, *a, tries=3, **kw):
    for i in range(tries):
        try:
            return fn(*a, **kw)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(4 * (i + 1))


def names(t):
    return ", ".join(a["name"] for a in (t.get("artists") or []) if a.get("name"))


# ---------------- cache ----------------

# Columns added to the first tables over time, in the order they were added (an old database gets each missing one;
# a new one gets them all in this order).
_UPGRADES_BEFORE_POOL = (
    ("artists", "source", "text"),
    ("artists", "heard_n", "integer"),
    ("tracks", "full_seconds", "real"),      # vocal seconds over the whole track
    ("tracks", "full_share", "real"),
    ("tracks", "full_at", "text"),
    ("tracks", "modern_score", "real"),      # rules/modernity.py and rules/vocal.py results
    ("tracks", "modern_evidence", "text"),
    ("tracks", "vocal_score", "real"),
    ("tracks", "vocal_evidence", "text"),
    ("tracks", "vtype", "text"),             # MUSIC_VIDEO_TYPE_ATV / OMV / UGC
    ("tracks", "cover_of", "text"),          # '' = checked, no older song with this title
    ("tracks", "full_method", "text"),       # 'panns' (fast); older rows were Demucs
    ("tracks", "features", "text"),          # JSON of the whole-track PANNs answer (voice_audio.voice_fast)
)
_UPGRADES_AFTER_POOL = (
    ("pool", "src_pl", "text"),
    ("tracks", "yt_twin", "text"),
    ("tracks", "url", "text"),
)


def add_missing_columns(con, upgrades):
    """Add each (table, column, type) the database does not have yet."""
    known = {}
    for table, column, kind in upgrades:
        if table not in known:
            known[table] = {r[1] for r in con.execute(f"pragma table_info({table})")}
        if column not in known[table]:
            con.execute(f"alter table {table} add column {column} {kind}")
            known[table].add(column)


def db():
    """A connection to the music database (WAL, long busy timeout), with its tables created or upgraded."""
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=120, check_same_thread=False)
    c.execute("pragma journal_mode=WAL")   # worker + keys + manual runs write at once (2026-10-24: "database is locked")
    c.execute("pragma busy_timeout=120000")
    c.executescript("""
    create table if not exists albums(album_id text primary key, year integer);
    create table if not exists seeds(videoId text primary key, title text, artists text, artist_id text,
        origin text, expanded_at text);
    create table if not exists artists(artist_id text primary key, name text, top_checked integer, top_sung integer,
        singer integer, checked_at text);
    create table if not exists tracks(videoId text primary key, title text, artists text, album_id text,
        lyrics_chars integer, earliest integer, evidence text, voice_active real, verdict text, reason text,
        checked_at text);
    """)
    add_missing_columns(c, _UPGRADES_BEFORE_POOL)
    # tracks skipped as unwanted, never added again
    c.execute("create table if not exists disliked(videoId text, title text, artists text, at text, "
              "primary key(videoId, title))")
    # Recovery 2026-11-22: the old installation had these tables/columns from
    # previous runs. The restored player must also work with a new, empty DB.
    c.execute("create table if not exists liked(videoId text primary key, title text, artists text, at text)")
    pool_table(c)
    plays_table(c)
    add_missing_columns(c, _UPGRADES_AFTER_POOL)
    c.commit()
    return c


def _nt(x):
    import unicodedata
    return unicodedata.normalize("NFC", x or "").strip().casefold()


_dis_cache = {"at": 0.0, "ids": set(), "titles": set(), "pairs": set()}


def _dis_refresh(con):
    if time.time() - _dis_cache["at"] < 2:
        return
    ids, titles, pairs = set(), set(), set()
    for vid, title, arts in con.execute("select videoId, title, artists from disliked").fetchall():
        if vid:
            ids.add(vid)
        else:
            titles.add(_nt(title))
        base = _nt(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", title or ""))
        a0 = _nt((arts or "").replace(" і ", ",").replace(" & ", ",").split(",")[0])
        if base:
            pairs.add((a0, base))
    _dis_cache.update(at=time.time(), ids=ids, titles=titles, pairs=pairs)


def disliked(con, t):
    """Alt+X'ed (or 👎 on YT): by videoId; by title when skipped outside the playlist (Chrome gives only the title);
    and by first artist + title without brackets — the same song uploaded under another videoId (2026-10-24: a
    skipped «Rip And Tear» came back as a second upload). Titles compared Unicode-normalized."""
    _dis_refresh(con)
    if t.get("videoId") in _dis_cache["ids"] or _nt(t.get("title")) in _dis_cache["titles"]:
        return True
    arts = t.get("artists")
    arts = names(t) if isinstance(arts, list) else (arts or "")
    base = _nt(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", t.get("title") or ""))
    a0 = _nt(arts.replace(" і ", ",").replace(" & ", ",").split(",")[0])
    return (a0, base) in _dis_cache["pairs"]


def album_year(con, aid):
    if not aid:
        return None
    with _lock:
        r = con.execute("select year from albums where album_id=?", (aid,)).fetchone()
    if r:
        return r[0]
    album = None
    try:
        album = retry(anon().get_album, aid)
        y = album.get("year")
        y = int(y) if str(y or "").isdigit() else None
    except Exception:
        y = None
    with _lock:
        import catalog
        catalog.capture_youtube_detail(con, "release", aid, album)
        con.execute("insert or replace into albums values(?,?)", (aid, y)); con.commit()
    return y


# ---------------- 2. year ----------------

def earliest(con, t):
    """Earliest release year anywhere on YT Music + title evidence. (year, evidence)."""
    title, arts = t.get("title") or "", names(t)
    aid = (t.get("album") or {}).get("id")
    own = t.get("album_year") or album_year(con, aid)
    years, ev = ([own], [f"album {own}"]) if own else ([], [])
    if CLASSICAL.search(f"{title} {arts}"):
        return 0, "classical repertoire"
    if COVER.search(title):
        return 0, "cover/arrangement of an older song"
    for m in re.findall(r"\b(19[5-9]\d|20[0-2]\d)\b", title):
        years.append(int(m)); ev.append(f"title {m}")
    # tracks from mixes/videos often carry no album: the search below then supplies the year;
    # for album tracks it looks for the same track on older albums / compilations
    if not years or min(years) >= MODERN_FROM:
        base, who = VARIANT.sub("", title).strip().lower(), {a.strip().lower() for a in arts.split(",") if a.strip()}
        try:
            import ytsearch
            hits = ytsearch.versions(arts, base, 20)
        except Exception:
            hits = []
        n = 0
        for h in hits:
            hb = VARIANT.sub("", h.get("title") or "").strip().lower()
            if not hb or not (hb == base or (len(hb) >= 4 and hb in base)):  # video titles carry "Artist - " etc.
                continue
            if not who & {a["name"].lower() for a in h.get("artists") or []}:
                continue
            y = album_year(con, (h.get("album") or {}).get("id"))
            if y:
                years.append(y); ev.append(f"{y}: {(h.get('album') or {}).get('name')}")
            n += 1
            if n >= 4:
                break
    if not years and t.get("videoId"):
        # user-uploaded videos have no album: the upload date is the earliest evidence we can get
        # (2026-10-23: 3 642 of 7 379 sampled tracks were dropped only for "no year")
        try:
            mf = (retry(anon().get_song, t["videoId"]).get("microformat") or {}).get("microformatDataRenderer") or {}
            up = str(mf.get("uploadDate") or mf.get("publishDate") or "")[:4]
            if up.isdigit():
                years.append(int(up)); ev.append(f"uploaded {up}")
        except Exception:
            pass
    if not years:
        return None, "no release year found"
    return min(years), "; ".join(ev)[:300]


# ---------------- 3. vocals ----------------

def lyrics_chars(vid):
    w = retry(anon().get_watch_playlist, videoId=vid, limit=1)
    if not w.get("lyrics"):
        return 0
    try:
        return len((retry(anon().get_lyrics, w["lyrics"]) or {}).get("lyrics") or "")
    except Exception:
        return 0


# ---------------- singing artist ----------------

ARTIST_TOP = 5   # popular songs of the artist checked for lyrics
# The owner 2026-10-20: "хорошо, если автор вообще работает без вокала" -> keep only artists whose popular songs are
# (almost) all lyric-free: 2+ of the top 5 with lyrics = a singing artist, all his tracks out


def artist_id(a):
    aid, name = a.get("id"), a.get("name") or ""
    if not aid and name:  # uploads/videos often carry the artist name only
        try:
            import ytsearch
            aid = ytsearch.artist_id(name)
        except Exception:
            aid = None
    return aid


def mark_singer(con, a, why):
    """Singing heard in a solo track of this artist. Only the SECOND such track marks him a singer (2026-10-24: one
    vocal track used to ban a mostly instrumental artist); his other tracks are then not downloaded again."""
    aid = artist_id(a)
    if aid:
        with _lock:
            r = con.execute("select coalesce(heard_n,0) from artists where artist_id=?", (aid,)).fetchone()
            n = (r[0] if r else 0) + 1
            con.execute("insert or ignore into artists(artist_id,name,singer,checked_at) values(?,?,0,datetime('now'))",
                        (aid, a.get("name")))
            con.execute("update artists set heard_n=?, singer=case when ?>=2 then 1 else singer end, source=? "
                        "where artist_id=?", (n, n, why, aid))
            con.commit()


def singer(con, a):
    """Is this artist a singer? = 2+ of the top ARTIST_TOP songs on the artist page have lyrics on YT Music.
    Catches songs whose own lyrics YT lacks (Rammstein, Shortparis, KAYA...). Cached per artist."""
    aid, name = artist_id(a), a.get("name") or ""
    if not aid:
        return False
    with _lock:
        r = con.execute("select singer from artists where artist_id=?", (aid,)).fetchone()
    if r:
        return bool(r[0])
    page = None
    try:
        page = retry(anon().get_artist, aid)
        songs = ((page.get("songs") or {}).get("results") or [])[:ARTIST_TOP]
    except Exception:
        songs = []
    sung = sum(1 for x in songs if x.get("videoId") and lyrics_chars(x["videoId"]))
    # 2026-10-24: 2+ of 5 banned mostly-instrumental artists (Uppermost) — every track is listened to anyway now
    is_singer = sung >= 4 or (0 < len(songs) <= 2 and sung == len(songs))
    with _lock:
        import catalog
        catalog.capture_youtube_detail(con, "artist", aid, page)
        con.execute("insert or replace into artists(artist_id,name,top_checked,top_sung,singer,checked_at,source) "
                    "values(?,?,?,?,?,datetime('now'),'lyrics of top songs')", (aid, name, len(songs), sung, int(is_singer)))
        con.commit()
    return is_singer


# ---------------- check one track ----------------

def check(con, t):
    """-> (verdict 'ok' | 'old' | 'vocal' | 'unknown', reason). Cached."""
    vid = t["videoId"]
    with _lock:
        r = con.execute("select verdict, reason, lyrics_chars, earliest from tracks where videoId=?", (vid,)).fetchone()
    if r and r[0] in ("old",) or (r and r[0] == "vocal" and str(r[1]).startswith(("lyrics", "featured"))):
        return r[0], r[1]
    if r and r[2] is not None and r[3] is not None:  # year and lyrics already known (earlier audio-era rows)
        return ("vocal", f"lyrics {r[2]} chars") if r[2] else ("ok", f"{r[3]}, no lyrics")
    title, arts = t.get("title") or "", names(t)

    def save(verdict, reason, **kw):
        with _lock:
            con.execute("insert or replace into tracks(videoId,title,artists,album_id,lyrics_chars,earliest,evidence,"
                        "voice_active,verdict,reason,checked_at) values(?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                        (vid, title, arts, (t.get("album") or {}).get("id"), kw.get("lyrics"), kw.get("year"),
                         kw.get("evidence"), kw.get("voice"), verdict, reason))
            con.commit()
        return verdict, reason

    if FEAT.search(title):
        return save("vocal", "featured singer in the title")
    year, evidence = earliest(con, t)
    if year is None:
        return save("unknown", evidence)
    if year < MODERN_FROM:
        return save("old", f"earliest {year or 'classical/cover'}: {evidence}", year=year, evidence=evidence)
    n = lyrics_chars(vid)
    if n:
        return save("vocal", f"lyrics {n} chars", lyrics=n, year=year, evidence=evidence)
    return save("ok", f"{year}, no lyrics", lyrics=n, year=year, evidence=evidence)


def heard(con, t):
    """Listening verdict (fast, whole track) -> (verdict, reason). Cached in tracks.full_*."""
    v = full_check(con, t["videoId"], t.get("title") or "", t.get("artists"))
    if v is None:
        return "unknown", "audio not available"
    if v == "calm":
        return "calm", "calm / lofi by sound"
    return ("vocal", "voice heard") if v else ("ok", "no voice in the whole track")







# ---------------- background worker: whole-track check ----------------
# The owner 2026-10-23: "надо всю продолжительность скачивать и слушать ... должна работать всегда в фоне, всё равно
# ресурсы простаивают". The worker listens to EVERY track of the playlist and of the prepared next list in full and
# throws out anything with singing; every few hours it takes new tracks from the search source into the pool.
# Whole-track calibration (seconds with vocals-stem/mix > 0.4): Strobe 31, Persona 2, Anyma Syren 17, Bicep Glue 10
# (instrumental / chops) vs Charlotte de Witte Overdrive 66, Kavinsky Nightcall 75, Adele Hello 228 (sung).
FULL_LEVEL, FULL_SECONDS, FULL_SHARE = "0.4", 10 ** 9, voice_audio.FAST_SHARE  # since PANNs: share of voiced 5 s windows only
# Switch for listening candidates (whole-track check). History: off/on 2026-10-23; OFF again 2026-10-24 — the owner:
# "давай проверку звука пока отложим, проверять звук будешь когда будут Alt+C нажатия". So candidates pass by
# year / lyrics / title / singer / cover / official release / farm rules only; audio is used just to fingerprint the
# tracks he 👍 (taste). Verdicts made by ear earlier stay remembered (vocal / calm stay out).
AUDIO = False


def cover_check(con, vid, title, artists):
    """The owner 2026-10-23: "только современные треки". A new instrumental/lofi version of an older song by someone else
    (Heat Waves 2020, Ordinary People 2004…) passes the album-year test, so: search the TITLE alone; the same title by
    another artist released before MODERN_FROM = an older original -> verdict 'cover'. Cached in tracks.cover_of.
    Strict by design: common titles that an older song already used are dropped too."""
    with _lock:
        r = con.execute("select cover_of from tracks where videoId=?", (vid,)).fetchone()
    if r and r[0] is not None:
        return r[0] or None
    base = VARIANT.sub("", re.sub(r"\((instrumental|lofi|lo-fi|slowed|sped up|remix)[^)]*\)", "", title or "",
                                  flags=re.I)).strip().lower()
    mine = {a.strip().lower() for a in (artists or "").split(",") if a.strip()}
    found = ""
    if base:
        try:
            import ytsearch
            hits = ytsearch.title_elsewhere(base, 10)
        except Exception:
            hits = []
        for h in hits:
            if VARIANT.sub("", h.get("title") or "").strip().lower() != base:
                continue
            if mine & {a["name"].lower() for a in h.get("artists") or []}:
                continue
            yr = album_year(con, (h.get("album") or {}).get("id"))
            if yr and yr < MODERN_FROM:
                found = f"{names(h)} — {h.get('title')} ({yr})"
                break
    with _lock:
        con.execute("update tracks set cover_of=? where videoId=?", (found, vid))
        if found:
            con.execute("update tracks set verdict='cover', reason=? where videoId=?", (f"older song: {found}", vid))
        con.commit()
    return found or None


def full_check(con, vid, title="", artists=None):
    """Whole-track verdict (PANNs) + AudioSet tags, cached. -> True (vocal) / False (clean) / None (no audio)."""
    with _lock:
        r = con.execute("select full_seconds, full_share, full_method, features from tracks where videoId=?",
                        (vid,)).fetchone()
    with _lock:
        con.execute("create table if not exists emb(videoId text primary key, vec blob, at text)")
        has_emb = con.execute("select 1 from emb where videoId=?", (vid,)).fetchone() is not None
    if r and r[0] is not None and r[2] == "panns" and '"energy"' in (r[3] or "") and has_emb:
        sec, share = r[0], r[1]
        res = json.loads(r[3])
    else:
        res = voice_audio.voice_fast(vid)
        if res is None:
            return None
        sec, share = res["voice_s"], res["share"]
        emb_b = res.pop("_emb", None)
        with _lock:
            if emb_b:
                con.execute("create table if not exists emb(videoId text primary key, vec blob, at text)")
                con.execute("insert or replace into emb values(?,?,datetime('now'))", (vid, emb_b))
            con.execute("insert or ignore into tracks(videoId,title) values(?,?)", (vid, title))
            con.execute("update tracks set full_seconds=?, full_share=?, features=?, full_method='panns', "
                        "full_at=datetime('now') where videoId=?", (sec, share, json.dumps(res), vid))
            con.commit()
    vocal = sec >= FULL_SECONDS or share >= FULL_SHARE
    if not vocal and not voice_audio.energetic(res):
        with _lock:
            con.execute("update tracks set verdict='calm', reason=? where videoId=?",
                        (f"calm: energy {res.get('energy')} vs calm {res.get('calm')}", vid))
            con.commit()
        return "calm"
    if vocal:
        with _lock:
            con.execute("update tracks set verdict='vocal', reason=? where videoId=?",
                        (f"whole track: voice in {round(share * 100)}% of 5 s windows ({sec} s)", vid))
            con.commit()
        if artists and len(artists) == 1:
            mark_singer(con, artists[0], f"heard in full: {title} ({sec} s)")
    return vocal


def pool_table(con):
    con.execute("create table if not exists pool(videoId text primary key, title text, artists text, "
                "added_at text, source text)")


def pool_add(con, rows, source):
    pool_table(con)
    with _lock:
        con.executemany("insert or ignore into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),?)",
                        [(r["videoId"], r.get("title"), r.get("artists"), source) for r in rows])
        con.commit()


def pool_ready(con):
    """Tracks for the playlist: in the pool, heard in full and clean, never skipped with Alt+X, not from a singer,
    not found vocal by any check. Newest first."""
    pool_table(con)
    sing = {r[0].lower() for r in con.execute("select name from artists where singer=1 and name is not null")}
    vtypes = dict(con.execute("select videoId, vtype from tracks where vtype is not null").fetchall())
    out = []
    for vid, title, arts in con.execute(
            "select p.videoId, p.title, p.artists from pool p join tracks t on t.videoId=p.videoId "
            "where (? = 0 or (t.full_method='panns' and t.full_seconds < ? and t.full_share < ?)) "
            "and coalesce(t.verdict,'ok') not in ('vocal','old','calm','cover') order by p.added_at desc",
            (int(AUDIO), FULL_SECONDS, FULL_SHARE)).fetchall():
        if disliked(con, {"videoId": vid, "title": title, "artists": arts}):  # artists: catch other uploads too
            continue
        if COVER.search(title or "") or CLASSICAL.search(f"{title} {arts}"):  # rules added after it was checked
            continue
        if re.search(r"\b(remaster\w*|anniversary|re-?recorded|redux|reissue)\b", title or "", re.I):
            continue  # same reissue words as rules/modernity.py (for tracks judged before it existed)
        if CALM_TITLE.search(f"{title} {arts}"):  # "Chill Beats Lofi — Coffee at Night", "Study Calm Sounds"…
            continue
        if FARM.search(arts or "") or vtypes.get(vid) not in OFFICIAL + ("SPOTIFY", "SOUNDCLOUD", "TIKTOK"):  # farms; uploads / type unknown
            continue
        if {a.strip().lower() for a in (arts or "").split(",")} & sing:
            continue
        out.append({"videoId": vid, "title": title, "artists": arts})
    # The owner: "чтобы под это действительно хотелось работать" — the most driving tracks (by sound) go first
    with _lock:
        en = {v: json.loads(f).get("energy", 0) for v, f in con.execute(
            "select videoId, features from tracks where features like '%\"energy\"%'")}
    out.sort(key=lambda t: -en.get(t["videoId"], 0))
    try:
        aff = affinity(con)   # listened-through artists / sources first (The owner: "прослушал — большой плюс")
    except Exception:
        aff = {}
    sc = taste_scores(con, [t["videoId"] for t in out])
    if sc:  # The owner: "особо меня цепляющее" — closest to what he likes first, the least like it left out
        out.sort(key=lambda t: -sc.get(t["videoId"], -1))
        scored = [t for t in out if t["videoId"] in sc]
        if len(scored) >= 40:
            cut = sorted(sc[t["videoId"]] for t in scored)[int(len(scored) * TASTE_CUT)]
            out = [t for t in out if sc.get(t["videoId"], cut) >= cut]
    if aff:
        rank = {t["videoId"]: i for i, t in enumerate(out)}
        out.sort(key=lambda t: (-aff.get(t["videoId"], 0), rank[t["videoId"]]))
    seen_t, uniq = set(), []
    for t in out:  # the same song uploaded twice (different videoIds) appears once
        k = (_nt((t.get("artists") or "").split(",")[0]), _nt(re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", t.get("title") or "")))
        if k not in seen_t:
            seen_t.add(k)
            uniq.append(t)
    out = uniq
    per, capped = {}, []
    for t in out:  # at most MAX_PER_ARTIST per (first) artist, most driving kept
        a0 = (t.get("artists") or "").split(",")[0].strip().lower()
        per[a0] = per.get(a0, 0) + 1
        if per[a0] <= MAX_PER_ARTIST:
            capped.append(t)
    return capped


def verdict(con, t, source_title=""):
    """Every rule for one track -> (verdict, reason). The two main criteria are separate modules (rules/):
    modernity (2022+ original, confidence 0..1) and vocal (strength of distracting vocals 0..1)."""
    from rules import modernity, vocal
    if str(t.get('videoId') or '').startswith('tt:'):
        from sources import tiktok
        return tiktok.judge(con, t, source_title)
    try:
        title = t.get("title")
        title = title if title and title.strip() else None
        artists = names(t)
        artists = artists if artists.strip() else None
        with _lock:
            con.execute("insert into tracks(videoId,title,artists) values(?,?,?) "
                        "on conflict(videoId) do update set title=coalesce(excluded.title,tracks.title), "
                        "artists=coalesce(excluded.artists,tracks.artists)",
                        (t["videoId"], title, artists))
            con.commit()
        if disliked(con, t):
            return "disliked", "Alt+X"
        vt = t.get("videoType")
        if vt:
            with _lock:
                con.execute("insert or ignore into tracks(videoId,title) values(?,?)", (t["videoId"], t.get("title")))
                con.execute("update tracks set vtype=? where videoId=?", (vt, t["videoId"])); con.commit()
            if vt not in OFFICIAL:
                return "ugc", f"not an official release ({vt})"
        if FARM.search(names(t)):
            return "farm", f"content-farm artist name: {names(t)}"
        m = modernity.assess(con, t)
        v = None
        if m.score >= modernity.PASS:
            if AUDIO:
                heard(con, t)  # listening feeds the vocal module's audio signal
            v = vocal.assess(con, t, source_title)
        out = "old" if m.score < modernity.PASS else ("vocal" if v.score >= vocal.OUT else "ok")
        why = f"modern {m.score:.2f} [{m.text()}]" + (f" | vocal {v.score:.2f} [{v.text()}]" if v else "")
        with _lock:
            con.execute("insert or ignore into tracks(videoId,title,artists) values(?,?,?)",
                        (t["videoId"], t.get("title"), names(t)))
            con.execute("update tracks set modern_score=?, modern_evidence=?, vocal_score=?, vocal_evidence=?, "
                        "verdict=case when verdict in ('calm','cover') then verdict else ? end, reason=? where videoId=?",
                        (m.score, m.text(), v.score if v else None, v.text() if v else None, out, why[:500], t["videoId"]))
            con.commit()
        return out, why
    except Exception as e:
        return "unknown", f"error {str(e)[:80]}"


# ---------------- shared filter constants (used by rules, pool_ready and the sources) ----------------
MAX_PER_ARTIST = 3  # no "12 tracks of one improviser" among the ready tracks


# ---------------- what the owner actually listens to ----------------
# The owner 2026-10-24: "если я прослушал трек — это уже большой плюс ему и подобным, я уже не говорю о Alt+C".
# A thread of the worker looks every LISTEN_POLL_S at Chrome's Windows media session (title, artist, position,
# length). When the track changes: listened to the end (>= 80 % or within the last 20 s) -> 'done' (strong plus);
# changed early without Alt+X -> 'early' (weak minus, never a ban). Table `plays`; per artist and per source the
# counts feed the playlist order (`affinity`), and done tracks become seeds (radio + related artists).


def plays_table(con):
    con.execute("create table if not exists plays(id integer primary key autoincrement, videoId text, title text, "
                "artists text, length_s real, heard_s real, outcome text, at text)")




def affinity(con):
    """Lasting preference: +1 for a completed artist, +0.5 for its source, +3 for a liked artist."""
    with _lock:
        rows = con.execute("select artists, videoId from plays where outcome='done'").fetchall()
        src_of = dict(con.execute("select videoId, coalesce(src_pl, source) from pool").fetchall())
        liked_arts = [r[0] for r in con.execute("select artists from liked")]
    art, src = {}, {}
    for arts, vid in rows:
        a0 = _nt((arts or "").replace(" і ", ",").replace(" & ", ",").split(",")[0])
        art[a0] = art.get(a0, 0) + 1
        if vid and src_of.get(vid):
            src[src_of[vid]] = src.get(src_of[vid], 0) + 0.5
    for arts in liked_arts:
        a0 = _nt((arts or "").split(",")[0])
        art[a0] = art.get(a0, 0) + 3
    with _lock:
        pool = con.execute("select videoId, artists, coalesce(src_pl, source) from pool").fetchall()
    return {vid: art.get(_nt((a or "").split(",")[0]), 0) + src.get(s, 0) for vid, a, s in pool}


# ---------------- taste: what hooks the owner ----------------
# The owner 2026-10-24: "плейлист ровный, не гавно, но … нужно чтобы ты научился подбирать что-то особо меня цепляющее".
# PANNs gives a 2048-d embedding per 5 s window = a "sound fingerprint" (timbre, rhythm, density, mood). Whole-track
# mean embeddings of what he LIKES (YT likes, tracks of his own playlists, Alt+C, his 5 references) and of what he
# THREW AWAY (Alt+X) form two reference sets. A candidate's score = closeness to the liked set − half its closeness to
# the thrown-away set (mean cosine to the k nearest of each). The playlist is ordered by this score; the weakest part
# is left out. Taste tracks are only fingerprinted: no verdicts, no singer marks (they may be old or sung).
TASTE_K, TASTE_CUT = 5, 0.25   # k nearest; drop the lowest-scoring quarter once enough is ready
# The owner 2026-10-24: a skipped (Alt+X) track never comes back, but its author / genre / similar sound must NOT be cut —
# "учитывать можно": similarity to skipped tracks only nudges the score down a little.
DISLIKE_WEIGHT = 0.2
OWN_PLAYLISTS_SKIP = ("Работа: современное без вокала", "Episodes for Later")


def emb_table(con):
    con.execute("create table if not exists emb(videoId text primary key, vec blob, at text)")


def embedding(con, vid):
    """Cached whole-track PANNs embedding (float16, L2-normalised) or None."""
    import numpy as np
    emb_table(con)
    with _lock:
        r = con.execute("select vec from emb where videoId=?", (vid,)).fetchone()
    if r:
        return np.frombuffer(r[0], dtype=np.float16).astype(np.float32)
    a = voice_audio.audio32(vid)
    if a is None:
        return None
    e = voice_audio.embedding_of(a)
    with _lock:
        con.execute("insert or replace into emb values(?,?,datetime('now'))", (vid, e.astype(np.float16).tobytes()))
        con.commit()
    return e


def taste_sets(con, y=None):
    """videoIds he likes / threw away. Account calls only for his own likes and playlists."""
    likes = set()
    if AUDIO:
        y = y or api()
        try:
            likes |= {t["videoId"] for t in (y.get_liked_songs(limit=2000).get("tracks") or []) if t.get("videoId")}
        except Exception as e:
            log(f"taste: liked songs failed {str(e)[:60]}")
        try:
            for p in y.get_library_playlists(limit=100):
                if p.get("title") in OWN_PLAYLISTS_SKIP or p.get("playlistId") in ("LM", target()):
                    continue
                ts = retry(y.get_playlist, p["playlistId"], limit=500).get("tracks") or []
                likes |= {t["videoId"] for t in ts if t.get("videoId")}
        except Exception as e:
            log(f"taste: own playlists failed {str(e)[:60]}")
    with _lock:
        likes |= {r[0] for r in con.execute("select videoId from liked")}
        likes |= {r[0] for r in con.execute("select videoId from seeds where origin='Ars reference'")}
        dis = {r[0] for r in con.execute("select videoId from disliked where videoId<>''")}
        if not AUDIO:  # audio only for Alt+C 👍 tracks (The owner 2026-10-24); other taste tracks are not listened to
            likes = {r[0] for r in con.execute("select videoId from liked")}
            dis = set()
        # a 👍 on Spotify / SoundCloud is listened to through its YouTube Music twin (same song, found when it was
        # checked); a track with no twin has no audio we listen to, so it does not enter the sound taste
        twin = dict(con.execute("select videoId, yt_twin from tracks where videoId like '%:%' and yt_twin is not null"))
        likes = {twin.get(v, v) for v in likes if ":" not in v or v in twin}
        dis = {twin.get(v, v) for v in dis if ":" not in v or v in twin}
    return likes - dis, dis


def taste_refresh(con, budget=60):
    """Fingerprint up to `budget` not-yet-fingerprinted taste tracks (likes first)."""
    likes, dis = taste_sets(con)
    emb_table(con)
    with _lock:
        have = {r[0] for r in con.execute("select videoId from emb")}
    todo = [v for v in list(likes) + list(dis) if v not in have][:budget]
    done = sum(1 for v in todo if preparation_allowed() and embedding(con, v) is not None) if AUDIO else 0
    with _lock:
        con.execute("create table if not exists taste(videoId text primary key, side integer)")  # 1 like, -1 dislike
        con.execute("delete from taste")
        con.executemany("insert or replace into taste values(?,1)", [(v,) for v in likes])
        con.executemany("insert or replace into taste values(?,-1)", [(v,) for v in dis])
        con.commit()
    return {"likes": len(likes), "dislikes": len(dis), "fingerprinted_now": done, "waiting": len(todo) - done}


def taste_scores(con, vids):
    """{videoId: score} for candidates that have a fingerprint; needs at least 10 liked fingerprints."""
    import numpy as np
    emb_table(con)
    with _lock:
        con.execute("create table if not exists taste(videoId text primary key, side integer)")
        rows = con.execute("select t.side, e.vec from taste t join emb e on e.videoId=t.videoId").fetchall()
        cand = dict(con.execute("select videoId, vec from emb where videoId in (select value from json_each(?))",
                                (json.dumps(list(vids)),)).fetchall()) if vids else {}
    pos = [np.frombuffer(v, dtype=np.float16).astype(np.float32) for s, v in rows if s == 1]
    neg = [np.frombuffer(v, dtype=np.float16).astype(np.float32) for s, v in rows if s == -1]
    if len(pos) < 10 or not cand:
        return {}
    P = np.stack(pos)
    N = np.stack(neg) if neg else None
    out = {}
    for vid, v in cand.items():
        e = np.frombuffer(v, dtype=np.float16).astype(np.float32)
        sp = np.sort(P @ e)[-TASTE_K:].mean()
        sn = np.sort(N @ e)[-TASTE_K:].mean() if N is not None else 0.0
        out[vid] = float(sp - DISLIKE_WEIGHT * sn)
    return out



def preparation_allowed():
    """Bulk work yields to any live player page; called between bounded units."""
    pages = sys.modules.get('page_bus')
    return pages is None or pages.alive()['pages'] == 0


def main():
    sys.modules.setdefault("music", sys.modules[__name__])  # sources/* do `import music`: reuse this instance
    p = argparse.ArgumentParser(
        description="ADHD Player (Music That Works): плеер поверх Spotify/YouTube Music/SoundCloud/TikTok.\n"
                    "worker — поиск и локальный сервер; player — открыть плеер и запустить фон при необходимости.\n"
                    "login — вход в YouTube Music для проверок; вход в Spotify: spotify.py login.\n"
                    "Настройка и ограничения: README.md.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd")
    for c in ("worker", "ensure-worker", "player", "login", "whoami", "names", "sources"):
        sp.add_parser(c)
    a = p.parse_args()
    cmd = a.cmd or "player"
    import worker   # after the alias above, so worker.py shares this module
    if cmd == "worker":
        return worker.run()
    if cmd == "ensure-worker":
        worker.ensure(foreground=True)
        return
    if cmd == "player":  # open the own player (starting the worker that serves it if needed)
        if worker.ensure():
            time.sleep(4)
        desktop.open_player(desktop.PLAYER_URL)
        log("opened player page " + desktop.PLAYER_URL)
        return
    if cmd == "login":
        return login()
    if cmd == "whoami":
        return print(json.dumps({"account": api().get_account_info().get("accountName")}, ensure_ascii=False))
    if cmd == "sources":  # what each source gives: found / passed / in pool / ready / 👍 / Alt+X
        from sources import common as src_common
        return print("\n".join(json.dumps(r, ensure_ascii=False) for r in src_common.report(db())))
    if cmd == "names":  # how users name their playlists: every title found, with the query and the sample yield
        from sources.user_playlists import disc_tables
        con = db(); disc_tables(con)
        rows = con.execute("select p.title, p.query, p.yield, p.n from pl p where p.title not like '(author%' "
                           "order by coalesce(p.yield,-1) desc, p.title").fetchall()
        print(f"{len(rows)} user playlists, {con.execute('select count(*) from q').fetchone()[0]} queries")
        return print("\n".join(f"{'' if y_ is None else round(y_ * 100):>4}%  {t}   ← {q}" for t, q, y_, n in rows))


if __name__ == "__main__":
    main()
