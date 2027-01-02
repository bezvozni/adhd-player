# Tests

Every test of the player lives here, grouped by area, the same way as in the other repositories of
the workspace (google-trends, fl-curiosity). The decision is [ADR-0001](../docs/adr/0001-tests-grouped-by-area.md). They run offline: no network, no accounts, no secrets
and no paths of the owner's PC. Scratch databases and audio go to `cache/` in the checkout, which
`tests/paths.py` creates; tests never touch the live player's files.

```
python -B -m unittest discover -s tests -t . -p "test_*.py"
node tests/page/test_player.cjs
```

The visual tests are a Playwright project with its own command and workflow: `cd tests/visual && npm ci && npx playwright test`
([tests/visual/README.md](visual/README.md)).

One area or one file: `python -B -m unittest discover -s tests/queue -t .` or
`python -B -m unittest tests.queue.test_play_queue`.

| Folder | What it checks | Main modules |
|---|---|---|
| `core/` | the music database: schema, feedback, listener vs catalog data, restored source contracts | `music.py`, `feedback.py`, `data_scopes.py` |
| `queue/` | what plays next: FIFO, fairness, selection, skips and misskips, mood, intro, preparation | `play_queue.py`, `player.py`, `misskip.py`, `session_mood.py`, `intro.py` |
| `sources/` | where tracks come from: source graph, providers, feeds, catalog, recommendation archive | `sources/`, `source_graph.py`, `catalog*.py`, `recommendation_archive.py`, `sc.py` |
| `audio/` | getting and reading audio: local files, Drive, staging, audio features, moments | `local_audio.py`, `drive_audio.py`, `audio_*.py`, `section_audio.py`, `voice_audio.py`, `moments/` |
| `desktop/` | the app on the PC: window, keys, volume and the worker's volume routes (`test_volume_routes.py`), exe build, self-update, live page swap, what installed exes and the restart helper rely on in `updates.py` (`test_update_contracts.py`, `test_update_helper.py`) | `desktop/`, `server.py`, `updates.py`, `volume_events.py`, `accounts.py` |
| `exe/` | the exe live on a CI Windows machine: real key presses, the Windows volume, the worker it starts ([tests/exe/README.md](exe/README.md)) | `desktop/windows/`, `server.py`, `page_bus.py`, `volume_events.py`, `volume/`, `player.html` |
| `soak/` | the live self-test on the owner's PC (#565): the watcher that reads the live player's logs and Windows peak meter without touching it, its rules and the issues it files; `test_soak.py` runs offline everywhere ([tests/soak/README.md](soak/README.md)) | the player's logs (`start_timing.py` lines, `keys.log`, `volume.log`, `worker.err`) |
| `volume/` | the volume module: one pinned example per rule, independent invariant random walks, a mutation gate that breaks each rule and expects a test to fail, the owner thread with a fake Endpoint (`test_owner.py`, `test_owner_endpoint.py`), the keys against the owner's answers (`test_keys_contract.py`), and the check that nothing else writes the Windows volume and the page keeps no copy of the rules (`test_one_writer.py`) ([ADR-0009](../docs/adr/0009-one-owner-of-the-windows-volume.md)) | `volume/`, `player.html` |
| `updater/` | the update module: its rules (one pinned example per rule, invariant walks written from the plan in #330, and a mutation gate that breaks each rule and expects a test to fail), staging an update ahead against a stand-in GitHub on 127.0.0.1 (`test_stage.py`), writing it into a stand-in folder with its backup, journal, undo and case-only renames (`test_swap.py`), and what a worker start does: recovery in `music.py`'s first lines and the boot swap (`test_boot.py`) ([ADR-0011](../docs/adr/0011-one-owner-of-every-update.md)) | `updater/` |
| `page/` | the player page `player.html` in node, without a browser | `player.html` |
| `visual/` | the player window in a real browser: baseline pictures of its states, and what it shows checked against the sound that is measured ([README](visual/README.md)) | `player.html`, `ui/` |
| `repo/` | the repository itself: board tooling, fork check, CI checks (ADR, privacy), third-party actions pinned to a commit (`test_action_pins.py`), this layout, docs that state values of the code | `project_board.py`, `dev/fork_check.py`, `.github/scripts/`, `README.md`, `dev/` |

## Adding a test

- Put `test_<what>.py` in the folder of the area it checks. A new area is a new folder with an
  `__init__.py`; without it `unittest discover` skips the folder silently.
- Take paths from `tests/paths.py` (`ROOT`, `CACHE`), not from `__file__`: a test file's own folder
  is not the repository root.
- `tests/repo/test_layout.py` fails when a `test_*` file is outside `tests/` (the carousel templates in `.github/scripts/` keep their own test beside them), a test folder has no
  `__init__.py`, CI stops running a test script, or a test file's `if __name__ == "__main__"` block is not at its end
  (run directly, the file would skip every test below it).
- Code that only runs on Windows is tested through mocks. A test that truly needs the owner's PC
  calls `unittest.skip` with the reason.
- A test that must press real keys or move the real Windows volume goes to `exe/` with
  `@live.ONLY_ON_CI`: it runs on a CI Windows machine, never on the owner's PC (ADR-0007).
