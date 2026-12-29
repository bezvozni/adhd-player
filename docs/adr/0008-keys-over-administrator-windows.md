# ADR-0008: The player keys over administrator windows come from a minimal helper

- **Status:** Accepted
- **Date:** 2026-12-30
- **Decided by:** the owner decided that the keys must work over every window
  ([#260](https://github.com/bezvozni/adhd-player/issues/260)); how, the agent, in the pull request of that issue

## Context

`keys.py` listens to the keyboard as an ordinary program. While the active window belongs to a program started as
administrator, Windows gives ordinary programs no keys (User Interface Privilege Isolation), so the player keys are
silent there. Only a program with administrator rights, or a signed one installed for UI access, still hears them.

`keys.py`, its Python and `ADHDPlayer.exe` lie in a folder that every program of the listener can write to, and
updates replace them without a question. Whatever runs from there as administrator hands administrator rights to
anything that can change those files.

## Decision

- `keys.py`, the worker and the shell stay ordinary programs. Nothing in the player's folder ever runs as
  administrator, except `ADHDPlayer.exe --admin-keys on|off` for a moment, after Windows' consent window.
- `ADHDPlayerKeys.exe` (`desktop/windows/exe/admin_keys_helper.c`) is the only part that keeps running as
  administrator. The listener turns it on in the tray menu. It lies in Program Files and is started by `keys.py`
  through a scheduled task that only administrators can change. The task has no trigger, and the helper ends 30 s
  after `keys.py` does.
- The helper is C without a runtime library and loads only `user32`, `kernel32` and `advapi32`. Do not write it in
  .NET or Python: those load whatever library the listener's environment variables name (`COR_PROFILER_PATH`,
  `PYTHONPATH`), any ordinary program can set these, and the task may be started without a question.
- The helper hands over only while the active window keeps `keys.py` from hearing the keyboard, and only: the presses
  and releases of the two player keys, if these type nothing (Ctrl, F-keys, media keys), and "another key went down"
  without its name while a player key is held. It has no files, no network and no arguments. Do not add any, and do
  not let it send other keys: any program can open a window named like the one of `keys.py`.
- All rules about taps and holds stay in `keys.py`. New keys are assigned only from presses `keys.py` hears itself,
  and never after a hold that the helper handed over.

## Alternatives

- **Run `keys.py` as administrator** through a scheduled task. Little code, but its script and Python can be changed
  by any program, and the worker could no longer replace it after an update.
- **AutoHotkey with UI access**, a ready tool that hears keys over administrator windows. It needs its own
  installation as administrator, and the player left AutoHotkey on 2026-12-08 because its script swallowed keys and
  kept disappearing.
- **A manifest with `uiAccess`** in our own exe needs a code-signing certificate; there is none.
- **`RegisterHotKey`** works over every window but takes the key away from the other programs, and Ctrl alone cannot
  be registered.
- **Only say that the keys are silent.** The owner decided against it.

## Consequences

- **Pros:** the keys work over every window except Windows' own consent and lock screens.
- **Costs:** one consent window when turning it on, with "unknown publisher", because the exe is not signed. When the
  helper changes, `AdminKeys.Version` rises and the listener confirms once more. A player key that types something
  (a letter) stays silent over administrator windows. A listener whose account is not an administrator gains nothing.
  A local build without Visual Studio's C compiler has no helper and no menu item for it.
- **Accepted:** a program that poses as `keys.py` and keeps a player key pressed can count and time the keys typed over
  an administrator window. It never learns which ones.
- **Not proven by CI:** the runner is an administrator account whose processes only get a lower integrity level. That
  an everyday account with Windows' split administrator token can start the task, cannot change it, and gets through
  the consent window has to be seen once on a real PC.

## Verification

- `tests/exe/test_keys_admin_live.py` — on Windows: without the helper the keys are deaf over an administrator
  window; with it taps, holds and shortcuts work there and count once elsewhere; the built helper loads only the three
  libraries; turning it off leaves nothing.
- `tests/desktop/test_windows_exe.py` — the helper's source takes no arguments, uses no files or network, and lets no
  typing key through; the names the three programs share are the same.
- `tests/desktop/test_keys.py` — what the helper hands over follows the same rules, and it cannot assign keys.
