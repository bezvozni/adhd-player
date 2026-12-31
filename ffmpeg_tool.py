"""Which ffmpeg the player uses, and how it gets one. The exe does not carry ffmpeg.

Where it is looked for:

  1. the player's own tools folder (MUSIC_TOOLS/ffmpeg/bin): what an older exe unpacked there, or the separate copy
     the listener asked for;
  2. the system: on PATH, or where an installer has just put it (desktop.system_programs).

No ffmpeg at all: the player installs the latest stable one without a question, into the system through the
package manager (desktop.system_install); when that is not there or fails, as a separate copy in the tools folder,
downloaded from the Windows release builds that ffmpeg.org links to.

A system ffmpeg that does not fit keeps being used, and the listener is asked (the page's status row, the tray menu):
update the system one, put a separate copy into the player's folder, or leave it. Their own installation is never
changed without that answer. MUSIC_NO_INSTALL=1 in the environment: nothing is ever installed without a request (CI).

The player is not tied to a version. It decodes audio to mono PCM through a pipe (intro.py, audio_features.py,
voice_audio.py), asks ffprobe for duration and format (local_audio.py, sources/tiktok.py), and yt-dlp repairs containers
with it. MIN_VERSION is the floor for that; ffprobe and https input must be there too.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import player_paths
import desktop
from worklog import log

HERE = player_paths.ROOT
# MUSIC_TOOLS: the exe points it at player\runtime\tools; a checkout keeps the shared tools folder beside the workspace.
TOOLS = Path(os.environ.get("MUSIC_TOOLS") or HERE.parents[1] / "tools")
SETTINGS = HERE / "state" / "ffmpeg.json"   # the listener's answer "leave it": {"keep": "<version text>"}
SUFFIX = ".exe" if sys.platform == "win32" else ""
MIN_VERSION = (5, 0)
PACKAGE = "Gyan.FFmpeg.Essentials"          # winget: the release build of gyan.dev, which ffmpeg.org links to
# Always the latest release; the same site serves its SHA-256 beside it.
RELEASE_ZIP = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
MAX_ZIP_BYTES = 400 * 1024 * 1024
ACTIONS = ("system", "folder", "keep")
RECHECK_S = 30 * 60                         # the listener may install, update or remove an ffmpeg meanwhile
RETRY_S = 6 * 3600                          # a failed installation of its own is not repeated sooner (100 MB each)

_state_lock = threading.Lock()
_work = threading.Lock()                    # one check or installation at a time
_state = {"state": "unknown"}
_chosen = None                              # (ffmpeg, ffprobe, source) the last check settled on
_said = None                                # the last line written to the log, so a repeated check stays quiet
_tried = None                               # when the player last started an installation nobody asked for


def folder_bin():
    return TOOLS / "ffmpeg" / "bin"


def _beside(ffmpeg):
    return Path(ffmpeg).with_name("ffprobe" + SUFFIX)


def _probe_for(ffmpeg):
    """ffprobe of the same installation; some systems keep the two in different folders."""
    beside = _beside(ffmpeg)
    if beside.is_file():
        return beside
    return next((Path(p) for p in desktop.system_programs("ffprobe")), beside)


def _locate():
    """(ffmpeg, ffprobe, source) without starting any program."""
    chosen = _chosen
    if chosen and chosen[0].is_file():
        return chosen
    own = folder_bin() / ("ffmpeg" + SUFFIX)
    if own.is_file():
        return own, _beside(own), "folder"
    for path in desktop.system_programs("ffmpeg"):
        return Path(path), _probe_for(path), "system"
    # Nothing yet: the place a separate copy will appear in, so callers fail as with any missing program.
    return own, _beside(own), None


def ffmpeg():
    return _locate()[0]


def ffprobe():
    return _locate()[1]


def location():
    """yt-dlp's ffmpeg_location: the folder that holds both programs, or None to let yt-dlp search PATH."""
    program, probe, source = _locate()
    return str(program.parent) if source and probe.parent == program.parent else None


def read_version(path):
    """{'text', 'release', 'https'} of an ffmpeg that runs; None when it does not run."""
    try:
        shown = subprocess.run([str(path), "-version"], capture_output=True, timeout=20,
                               creationflags=desktop.NO_WINDOW)
        match = re.match(rb"ffmpeg version (\S+)", shown.stdout)
        if shown.returncode or not match:
            return None
        protocols = subprocess.run([str(path), "-hide_banner", "-protocols"], capture_output=True, timeout=20,
                                   creationflags=desktop.NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    text = match.group(1).decode("ascii", "replace")
    # "7.1.1-essentials_build-www.gyan.dev", "n6.1", "6.1.1-3ubuntu5"; a development build ("N-118193-g…",
    # "2026-12-07-git-…") has no release number and counts as new.
    number = re.match(r"n?(\d+)\.(\d+)(?:\.(\d+))?", text)
    release = tuple(int(part) for part in number.groups(default="0")) if number else None
    return {"text": text, "release": release, "https": bool(re.search(rb"^\s*https\s*$", protocols, re.M))}


def short(info):
    """What the listener sees: "9.1", "7.1.1", or the build name of a development build."""
    if info["release"]:
        return ".".join(str(part) for part in info["release"]).removesuffix(".0")
    return info["text"][:24]


def misfit(info, probe):
    """Why this ffmpeg does not fit, or None."""
    if info["release"] and info["release"][:2] < MIN_VERSION:
        return "old"
    if not Path(probe).is_file():
        return "no_ffprobe"
    if not info["https"]:
        return "no_https"
    return None


def _kept():
    try:
        return str(json.loads(SETTINGS.read_text(encoding="utf-8")).get("keep") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _keep(text):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    temporary = SETTINGS.with_suffix(".tmp")
    temporary.write_text(json.dumps({"keep": text}), encoding="utf-8")
    os.replace(temporary, SETTINGS)


def _set(**values):
    global _state
    with _state_lock:
        _state = values
    return values


def _update(**values):
    with _state_lock:
        _state.update(values)


def _say(line):
    global _said
    if line != _said:
        _said = line
        log(line)


def installable():
    """Can the player install an ffmpeg by itself here? Only on Windows: elsewhere the listener's package manager."""
    return sys.platform == "win32"


def status():
    """For the page and the tray: state is unknown, ok, installing, question or missing."""
    with _state_lock:
        return dict(_state, needs=".".join(str(part) for part in MIN_VERSION), installable=installable())


def check(error=None):
    """Look at what is there and settle on one ffmpeg. Starts the candidates to read their versions."""
    global _chosen
    own = folder_bin() / ("ffmpeg" + SUFFIX)
    info = read_version(own) if own.is_file() else None
    if info:
        # The player's own copy is never questioned: the listener, or an earlier exe, put it there for the player.
        _chosen = own, _beside(own), "folder"
        return _set(state="ok", source="folder", version=short(info), path=str(own))
    running = []
    for path in desktop.system_programs("ffmpeg"):
        info = read_version(path)
        if info:
            running.append((Path(path), _probe_for(path), info))
    for path, probe, info in running:
        if not misfit(info, probe):
            _chosen = path, probe, "system"
            return _set(state="ok", source="system", version=short(info), path=str(path))
    if not running:
        _chosen = None
        return _set(state="missing", error=error)
    path, probe, info = running[0]
    _chosen = path, probe, "system"
    reason = misfit(info, probe)
    if _kept() == info["text"]:
        return _set(state="ok", source="system", version=short(info), path=str(path), kept=reason)
    return _set(state="question", source="system", version=short(info), path=str(path), reason=reason, error=error)


def ensure():
    """Find ffmpeg; with none at all, install the latest stable one without a question."""
    global _tried
    with _work:
        found = check()
        if found["state"] == "ok":
            _say(f"ffmpeg: {found['version']} ({found['source']}) at {found['path']}")
            return found
        if found["state"] == "question":
            _say(f"ffmpeg: the system one ({found['version']}) does not fit ({found['reason']}); asking the listener")
            return found
        if not installable() or os.environ.get("MUSIC_NO_INSTALL"):
            _say("ffmpeg: not found, and nothing is installed here without a request")
            return found
        if _tried is not None and time.monotonic() - _tried < RETRY_S:
            return found
        _tried = time.monotonic()
        _say("ffmpeg: none on this PC; installing the latest stable one")
        if _install_system()["state"] == "ok":
            return status()
        return _install_folder()


def maintain(pause=RECHECK_S):
    """The worker's thread: settle on an ffmpeg at start, then look again now and then. A first launch without the
    internet gets its installation on a later pass."""
    while True:
        try:
            ensure()
        except Exception as error:
            _say(f"ffmpeg: check failed: {type(error).__name__} {str(error)[:120]}")
        time.sleep(pause)


def choose(action):
    """The listener's answer, or the tray menu: 'system' update, 'folder' copy, or 'keep' what is there."""
    if action not in ACTIONS:
        raise ValueError("unknown action")
    if not _work.acquire(timeout=30):
        return status()   # an installation is running: a second click does not queue another one
    try:
        if action == "keep":
            found = check()
            if found["state"] == "question":
                info = read_version(found["path"])
                if info:
                    _keep(info["text"])
                    _say(f"ffmpeg: the listener keeps the system one ({found['version']})")
            return check()
        if not installable():
            return check("not_installable")
        return _install_system() if action == "system" else _install_folder()
    finally:
        _work.release()


def _install_system():
    _set(state="installing", installing="system")
    ok = desktop.system_install(PACKAGE, log)
    found = check(None if ok else "system_install_failed")
    if found["state"] == "ok":
        _say(f"ffmpeg: {found['version']} ({found['source']}) at {found['path']}")
    return found


def _install_folder():
    _set(state="installing", installing="folder", progress=0)
    try:
        install_folder_copy(lambda percent: _update(progress=percent))
    except Exception as error:   # the network, the disk, a changed archive: report it and stay with what there is
        _say(f"ffmpeg: the separate copy failed: {type(error).__name__} {str(error)[:120]}")
        return check("download_failed")
    found = check()
    _say(f"ffmpeg: separate copy {found.get('version')} in {folder_bin()}")
    return found


def _fetch(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": "adhd-player"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read(limit)


def install_folder_copy(progress=lambda percent: None, release=RELEASE_ZIP):
    """Download the latest release build, check its SHA-256, and unpack ffmpeg and ffprobe into the tools folder."""
    expected = _fetch(release + ".sha256", 200).decode("ascii", "replace").split()[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("no SHA-256 for the release build")
    target = folder_bin()
    target.mkdir(parents=True, exist_ok=True)
    archive = target.parent / "download.part"
    digest = hashlib.sha256()
    request = urllib.request.Request(release, headers={"User-Agent": "adhd-player"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, open(archive, "wb") as out:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_ZIP_BYTES:
                    raise ValueError("release build is larger than expected")
                digest.update(chunk)
                out.write(chunk)
                if total:
                    progress(min(99, done * 100 // total))
        if digest.hexdigest() != expected:
            raise ValueError("release build differs from its published SHA-256")
        wanted = {"ffmpeg.exe", "ffprobe.exe", "LICENSE"}
        with zipfile.ZipFile(archive) as packed:
            members = {Path(name).name: name for name in packed.namelist()
                       if Path(name).name in wanted and (name.endswith("/LICENSE") or "/bin/" in name)}
            if not {"ffmpeg.exe", "ffprobe.exe"} <= set(members):
                raise ValueError("release build has no ffmpeg.exe and ffprobe.exe")
            for name, member in members.items():
                part = target / (name + ".part")
                with packed.open(member) as source, open(part, "wb") as out:
                    while True:
                        chunk = source.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                os.replace(part, target / name)
    finally:
        try:
            archive.unlink()
        except OSError:
            pass
    progress(100)
