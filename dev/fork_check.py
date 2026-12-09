# -*- coding: utf-8 -*-
"""M08: is this fork ready to run and to send a pull request from?

  python -B dev/fork_check.py         -> one line per check, exit 1 if anything private is tracked by git

Checks only facts a contributor can fix: the Python version, the packages from requirements.txt that the
player imports, and that no private file (sign-ins, browser profile, databases, listening history, downloaded
audio, keys) is tracked by git. It never opens or prints the content of a private file.
"""
import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIN_PYTHON = (3, 10)   # no 3.11-only syntax or modules found in the code (checked 2026-12-03)
# import name -> pip name; the ones every listener needs (numpy / sentence-transformers are optional extras)
REQUIRED = {"ytmusicapi": "ytmusicapi", "yt_dlp": "yt-dlp", "psutil": "psutil", "websocket": "websocket-client"}
PRIVATE_DIRS = ("auth/", "browser/", "cache/", "library/", "state/", "models/", "devtools/")
PRIVATE_SUFFIXES = (".sqlite", ".sqlite3", ".db", ".key", ".pem", ".dpapi", ".log", ".exe", ".dll", ".zip")
PRIVATE_NAMES = (".env", "cookies.txt", "headers_auth.json", "oauth.json", "browser.json")


def private(path):
    p = path.replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    if any(p.startswith(d) for d in PRIVATE_DIRS):
        return True
    if name in PRIVATE_NAMES or (name.startswith(".env.") and name != ".env.example"):
        return True
    return name.lower().endswith(PRIVATE_SUFFIXES) or ".sqlite" in name.lower()


def tracked(root=HERE):
    out = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def checks(files, version=sys.version_info[:2], find=importlib.util.find_spec):
    """[(ok, blocking, text)]; blocking problems would leak private data or stop the player from starting."""
    res = [(tuple(version) >= MIN_PYTHON, True,
            "Python %d.%d (need %d.%d+)" % (*version, *MIN_PYTHON))]
    missing = [pip for mod, pip in REQUIRED.items() if find(mod) is None]
    res.append((not missing, True, "packages: " + ("ok" if not missing else
                "missing " + ", ".join(missing) + " -> pip install -r requirements.txt")))
    leaked = [f for f in files if private(f)]
    res.append((not leaked, True, "private files tracked by git: " + ("none" if not leaked else
                ", ".join(leaked[:10]) + (" …" if len(leaked) > 10 else "") + " -> git rm --cached them")))
    guest = os.path.exists(os.path.join(HERE, "guest_catalog.py"))
    res.append((guest, False, "guest start: open http://127.0.0.1:8791/?guest (no sign-in)" if guest
                else "guest start: guest_catalog.py missing"))
    return res


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        files = tracked()
    except (OSError, subprocess.CalledProcessError):
        print("✗ not a git checkout: fork the repository and clone your fork")
        return 1
    bad = 0
    for ok, blocking, text in checks(files):
        print(("✓ " if ok else "✗ " if blocking else "· ") + text)
        bad += (not ok) and blocking
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
