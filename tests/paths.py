"""Paths shared by the tests: the repository root and the scratch folder.

Tests never reach outside the repository: no paths of the owner's PC, no network, no accounts.
Scratch databases and audio go to ``cache/`` in the checkout (git-ignored), never to the live player's files.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
CACHE = ROOT / "cache"
CACHE.mkdir(exist_ok=True)
