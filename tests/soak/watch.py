"""The live self-test's watcher (#565): follows the live player on the owner's PC while the owner listens, without
touching it, and turns what a listener would notice into findings and issues.

    python -B -m tests.soak.watch [--player DIR] [--since HOURS] [--once] [--file-issues --bot PATH]

It reads the player's own logs from where they end (and the last --since hours of them at the start): cache/worker.log,
cache/keys.log, cache/volume.log and new tracebacks in cache/worker.err. With the meter on (the default on Windows)
it also samples the player's audio session on Windows and asks GET /api/volume/state whether the page says it
sounds (tests/soak/meter.py). It never calls a route that changes anything, never presses a key and never writes into
the player's folder.

Every --every seconds it writes, into --state (the checkout's cache/soak by default, git-ignored): events.jsonl (the
events, already stripped of listening history), report.json and summary.txt (the measures of the last day and the
findings). With --file-issues it opens or updates issues through the workspace bot (tests/soak/issues.py); without it
it only prints what it would file.
"""
import argparse
import collections
import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

from tests.soak import events as ev
from tests.soak import issues, rules

ROOT = Path(__file__).resolve().parents[2]
VOLUME_STATE = "http://127.0.0.1:8791/api/volume/state"
ISSUES_EVERY_S = 1800     # GitHub without a token allows 60 requests an hour; a look costs about six
VOLUME_EVERY_S = 60       # keep one volume reading a minute for the summary, and every one that breaks a rule


class Tail:
    """New whole lines of a file that another process appends to; starts over when the file was replaced."""

    def __init__(self, path, from_start):
        self.path, self.pos, self.rest = Path(path), 0, ""
        if not from_start:
            self.pos = self.path.stat().st_size if self.path.exists() else 0

    def lines(self):
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:
            self.pos, self.rest = 0, ""
        if size == self.pos:
            return []
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read(size - self.pos)
        self.pos = size
        text = self.rest + data.decode("utf-8", errors="replace")
        parts = text.split("\n")
        self.rest = parts.pop()
        return [part.rstrip("\r") for part in parts]


class Watcher:
    def __init__(self, player, state, since_h, meter):
        cache = Path(player) / "cache"
        start = since_h > 0
        self.since = time.time() - since_h * 3600
        self.tails = {
            "worker": Tail(cache / "worker.log", start),
            "keys": Tail(cache / "keys.log", start),
            "volume": Tail(cache / "volume.log", start),
            "err": Tail(cache / "worker.err", False),   # no times in it: only what comes from now on
        }
        self.commit_file = Path(player) / ".source-sha"
        self.state_dir = Path(state)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.events = collections.deque()
        self.lock = threading.Lock()
        self.last_volume = 0
        self.meter = meter
        self.meter_note = "off"
        self.looked = 0

    def add(self, found):
        if not found:
            return
        with self.lock:
            self.events.extend(found)
            with open(self.state_dir / "events.jsonl", "a", encoding="utf-8") as f:
                for e in found:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def read(self):
        found = []
        for line in self.tails["worker"].lines():
            e = ev.parse_worker(line)
            if e and e["t"] >= self.since:
                found.append(e)
        for line in self.tails["keys"].lines():
            e = ev.parse_keys(line)
            if e and e["t"] >= self.since:
                found.append(e)
        for line in self.tails["volume"].lines():
            e = ev.parse_volume(line)
            if e and e["t"] >= self.since and (e["t"] - self.last_volume >= VOLUME_EVERY_S or rules._louder(e)):
                self.last_volume = e["t"]
                found.append(e)
        found += ev.parse_tracebacks(self.tails["err"].lines(), time.time())
        self.add(found)
        return len(found)

    def prune(self, now):
        with self.lock:
            while self.events and self.events[0]["t"] < now - rules.WINDOW_H * 3600:
                self.events.popleft()

    def run_meter(self, stop):
        from tests.soak import meter
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception as error:   # no pycaw or not Windows: the watcher goes on with the logs alone
            self.meter_note = f"unavailable ({type(error).__name__})"
            return
        silences, meters, sounding, looked, asked = meter.Silences(), [], False, 0, 0
        self.meter_note = "on"
        while not stop.is_set():
            now = time.time()
            if now - looked > 10:
                looked = now
                try:
                    meters = meter.sessions()
                except Exception as error:
                    self.meter_note, meters = f"failing ({type(error).__name__})", []
            if now - asked >= 1:
                asked = now
                try:
                    with urllib.request.urlopen(VOLUME_STATE, timeout=1) as answer:
                        state = json.load(answer)
                    sounding = bool(state.get("sounding")) and bool(state.get("lead"))
                except Exception:
                    sounding = False   # unknown: judge no silence
            self.add(silences.feed(now, meter.peak(meters) if meters else None, sounding and bool(meters)))
            stop.wait(meter.SAMPLE_S)

    def commit(self):
        try:
            return self.commit_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def evaluate(self, now):
        with self.lock:
            snapshot = list(self.events)
        found = rules.findings(snapshot, now)
        measures = rules.summary(snapshot, now)
        report = {"at": ev.clock(now), "commit": self.commit(), "meter": self.meter_note, "events": len(snapshot),
                  "measures": measures, "findings": found}
        (self.state_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        lines = [f"Live self-test, {report['at']}, player {report['commit'][:12]}, meter {self.meter_note}, "
                 f"{len(snapshot)} events in the last {rules.WINDOW_H} h", ""]
        for name, m in measures.items():
            if m["n"]:
                lines.append(f"  {name:22} n={m['n']:<5} median={m['median']:<8} p95={m['p95']:<8} worst={m['worst']}")
        lines += ["", f"Findings: {len(found)}"]
        lines += [f"  {f['key']}: {f['count']}x, worst {f['worst']} {f['unit']} - {f['title']}" for f in found]
        (self.state_dir / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return found, "\n".join(lines)

    def told(self):
        path = self.state_dir / "state.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"told_at": {}}

    def report_issues(self, found, now, args):
        if not found or now - self.looked < ISSUES_EVERY_S:
            return
        self.looked = now
        state = self.told()
        try:
            known = issues.read_issues(args.bot_login)
        except Exception as error:
            print(f"GitHub unreadable, nothing filed this pass: {type(error).__name__}: {error}", flush=True)
            return
        for action in issues.plan(found, known, state["told_at"], now, self.commit()):
            if action["do"] == "open":
                print("New issue:", action["title"], flush=True)
            elif action["do"] == "comment":
                print(f"Seen again, comment on #{action['number']}: {', '.join(action['keys'])}", flush=True)
            else:
                continue
            if args.file_issues:
                try:
                    print("  ", issues.file(action, Path(args.bot), args.bot_python, self.state_dir), flush=True)
                    for key in action["keys"]:
                        state["told_at"][key] = now
                except Exception as error:
                    print(f"   not filed: {error}", flush=True)
        (self.state_dir / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--player", default=os.environ.get("ADHD_PLAYER_DIR") or str(Path.home() / "Desktop" / "player"))
    parser.add_argument("--state", default=str(ROOT / "cache" / "soak"))
    parser.add_argument("--since", type=float, default=24.0, help="hours of the logs to read at the start")
    parser.add_argument("--every", type=float, default=300.0, help="seconds between evaluations")
    parser.add_argument("--once", action="store_true", help="read, evaluate once and exit")
    parser.add_argument("--no-meter", action="store_true")
    parser.add_argument("--file-issues", action="store_true", help="open and comment issues through the bot")
    parser.add_argument("--bot", default="", help="path of the workspace github_bot.py")
    parser.add_argument("--bot-python", default=sys.executable)
    parser.add_argument("--bot-login", default="my-disintegration[bot]", help="the login the bot opens issues as")
    args = parser.parse_args(argv)
    if args.file_issues and not args.bot:
        parser.error("--file-issues needs --bot")
    if not (Path(args.player) / "cache").is_dir():
        parser.error(f"no player folder with a cache at {args.player}")
    watcher = Watcher(args.player, args.state, args.since, meter=not args.no_meter)
    stop = threading.Event()
    if not args.no_meter and not args.once and sys.platform == "win32":
        threading.Thread(target=watcher.run_meter, args=(stop,), daemon=True).start()
    try:
        while True:
            watcher.read()
            now = time.time()
            watcher.prune(now)
            found, text = watcher.evaluate(now)
            print(text, flush=True)
            watcher.report_issues(found, now, args)
            if args.once:
                return 0
            deadline = time.time() + args.every
            while time.time() < deadline:
                time.sleep(min(5.0, max(0.0, deadline - time.time())))
                watcher.read()
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()


if __name__ == "__main__":
    sys.exit(main())
