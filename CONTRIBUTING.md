# Contributing: your own fork, your own music, one pull request

ADHD Player is used from **your own fork**. You run it on your computer, connect your own services (or none),
change it in plain words with a coding agent, and send a tested change back as a pull request.

## 1. Fork and run

1. Press **Fork** on GitHub, then clone your fork:
   `git clone https://github.com/<you>/adhd-player && cd adhd-player`
2. Install Python 3.10+ and the packages: `pip install -r requirements.txt`
   (`numpy`, `sentence-transformers` and `pyarrow` are optional extras for mood and embedding features).
3. Check the checkout: `python -B dev/fork_check.py`. Every line should start with ✓.
4. Start the player: `python music.py player`. It starts the background worker and opens
   <http://127.0.0.1:8791>.

## 2. Start as a guest, then connect your own services

- **Guest:** open <http://127.0.0.1:8791/?guest>. It plays from sources that need no sign-in, and nothing is
  learned about you.
- **YouTube Music:** `python music.py login`. **Spotify:** `python spotify.py login`. SoundCloud and TikTok use
  the private Firefox profile in `browser/`; `python accounts.py` shows which services are signed in.
- Sign-ins, the browser profile, the database, your listening history and downloaded audio live in
  `auth/`, `browser/`, `cache/`, `state/` and `library/`. These folders are in `.gitignore` and never leave your
  computer. `dev/fork_check.py` fails if any of them is tracked by git.

## 3. Change the player in your own words

Open the fork in a coding agent and describe what you want to see or hear, for example
"Small covers look blurry on my big screen." The agent follows [AGENTS.md](AGENTS.md): it records the wish,
makes one change, checks it and prepares a pull request.

Checks before a pull request:

```
python -B -m unittest discover -s tests -t . -p "test_*.py"
node tests/page/test_player.cjs
python -B dev/fork_check.py
```

The player keys (`desktop/windows/hotkeys/keys.py`) only run on Windows; their logic is tested anywhere by `tests/desktop/test_keys.py`. Where tests go: [tests/README.md](tests/README.md). Say in the pull request if you could not run them on Windows.

## 4. Send it back

1. Work on a branch: `git switch -c my-change`.
2. Push to your fork and open a pull request into `bezvozni/adhd-player`.
3. Fill in the template: **what the listener wanted** (in their words), **what changed** (what a listener can
   now see or hear) and **how to check it** (commands or listening steps, and what you observed).
4. Never attach logs, databases or screenshots that show someone's account or history.

The player's principle: it should play the music the listener wants. Whether selection is good enough for a
public release is the listener's call, not the contributor's.
