# Architecture Decision Records (ADR)

Consequential decisions of this repository, in [MADR](https://adr.github.io/madr/) form, each tied to the tests that enforce it. Carousel core rules, `bezvozni/agentic-carousel` `protocols/CORE_RULES.md`.

## Index

| ID | Status | Decision | Verification |
|---|---|---|---|
| [0001](0001-tests-grouped-by-area.md) | Accepted | Every test lives in `tests/<area>/`, paths from `tests/paths.py`, one discover command in CI | `tests/repo/test_layout.py` |
| [0002](0002-exe-carries-no-ffmpeg.md) | Accepted | The exe carries no ffmpeg: the player uses the system one, installs the latest stable one when there is none, and asks before touching one that does not fit | `tests/desktop/test_ffmpeg_tool.py` |
| [0003](0003-drive-sign-in-without-rclone.md) | Accepted | The Google Drive sign-in is the player's own code (local address, PKCE, token renewed at Google); the exe carries no rclone and the player never borrows rclone's shared client | `tests/audio/test_drive_audio.py` |
| [0005](0005-exe-carries-no-python.md) | Accepted | The exe carries no Python: the first start downloads the official embeddable Python and the locked wheels into the player's folder, each checked by SHA-256; a system Python is never used | `tests/desktop/test_runtime_packages.py` |
| [0006](0006-visual-tests-in-a-real-browser.md) | Accepted | The player window is tested in a real browser against a stand-in worker: baseline pictures on Linux, and what the window shows checked against the sound that is measured | `tests/visual/states.spec.mjs`, `tests/repo/test_layout.py` |
| [0007](0007-exe-live-tests-on-a-windows-runner.md) | Accepted | The exe's keys and volume are tested live on a CI Windows runner only; a repeated failure opens an issue | `tests/exe/test_findings.py` |
| [0008](0008-keys-over-administrator-windows.md) | Accepted | The player keys stay an ordinary program; over administrator windows a separate minimal helper, turned on by the listener, hands over the two player keys and never says which other key was pressed | `tests/exe/test_keys_admin_live.py`, `tests/desktop/test_windows_exe.py`, `tests/desktop/test_keys.py` |
| [0009](0009-one-owner-of-the-windows-volume.md) | Accepted | The worker's volume module alone writes the Windows volume and tags its own changes; its rules live in `volume/flow.py`; the page only applies the gain, reports and draws the scale; the keys only send commands; `adhd-player.volume-flow` stays the one store; wired in by #285, which carries the keys of #286 | `tests/volume/test_flow.py`, `tests/volume/test_flow_invariants.py`, `tests/volume/test_mutations.py`, `tests/volume/test_owner.py`, `tests/volume/test_one_writer.py`, `tests/volume/test_keys_contract.py`, `tests/desktop/test_volume_routes.py` |
| [0010](0010-module-map.md) | Accepted | The player has 14 modules, each the one owner of its shared state, kept in `tests/repo/module_map.py`; files started by path stay put, a moved module leaves a `sys.modules` stub, a module `music.py` loads never imports `music` at load time, and the window-worker contract works both ways | `tests/repo/test_module_boundaries.py`, `tests/repo/test_launch_paths.py`, `tests/repo/test_worker_contracts.py`, `tests/repo/test_ci_paths.py`, `tests/repo/test_music_load_imports.py` |
| [0011](0011-one-owner-of-every-update.md) | Proposed | The update module `updater/` alone decides every update (page, reload, worker restart, packages, the exe's swap); its rules are pure functions in `updater/rules.py` with pinned tests, invariant walks and a mutation gate; `updates.py` stays the facade at its path; Accepted at the switch, when nothing else writes the code tree | `tests/updater/test_rules.py`, `tests/updater/test_rules_invariants.py`, `tests/updater/test_mutations.py`, `tests/updater/test_rules_match_updates.py` |
| [0013](0013-the-player-never-moves-the-windows-volume.md) | Accepted | The player never moves the Windows volume by itself: its only Windows sets are a tap's raise that needs Windows and a held key's step; the gain stays at or under 0 dB, so Windows is the listener's maximum; amends ADR-0009 (no return to 50%) | `tests/volume/test_flow_invariants.py`, `tests/volume/test_mutations.py`, `tests/volume/test_owner.py`, `tests/exe/test_volume_e2e_live.py` |

## Rules

1. A new ADR starts from [0000-template.md](0000-template.md) as `NNNN-short-title.md` and gets a row above.
2. An accepted ADR is not rewritten. A changed decision is a new ADR marked `Supersedes ADR-XXXX`; the old one becomes `Superseded by ADR-YYYY`.
3. `## Verification` names, in backticks, the tests or checks that fail when the decision is broken. An ADR without one stays `Proposed`. CI (`.github/scripts/check_adr.py`) fails when an ADR is missing from this index or names a file that does not exist.
