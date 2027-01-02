"""Findings of the live self-test as issues (#565), in the manner of tests/exe/findings.py.

A finding with no issue gets one (NEW_ISSUES_PER_RUN at most in a pass); one with an open issue gets a comment there
when QUIET_HOURS have passed since it was last told and it happened again since; an issue closed as not planned or
as a duplicate keeps its finding quiet; one closed as fixed that happens again gets a new issue naming it. The hidden
line `<!-- soak-finding: <key> -->` ties an issue to its rule. The soak-findings workflow labels an issue the
workspace bot opens with that line `soak-finding` and `agent-ready`, so the task loop takes it to a pull request.

plan() and body() are pure and tested offline. read_issues() reads the public repository without a token;
file() writes only through the workspace GitHub bot (AGENTS.md section 4, "Who writes to GitHub").
"""
import datetime
import json
import subprocess
import urllib.request

from tests.soak import rules
from tests.soak.events import clock

REPO = "bezvozni/adhd-player"
LABEL = "soak-finding"
NEW_ISSUES_PER_RUN = 3
QUIET_HOURS = 24
QUIET_REASONS = ("not_planned", "duplicate")


def mark(key):
    return f"<!-- {LABEL}: {key} -->"


def _number(value, unit):
    if isinstance(value, float) and not value.is_integer():
        value = round(value, 2)
    elif isinstance(value, float):
        value = int(value)
    return f"{value} {unit}".strip()


def told(finding, commit="", mode="listen"):
    """What a finding says, in an issue or a comment."""
    who = "while the owner listened (the watcher only read the logs)" if mode == "listen" else "while a robot drove a copy of the player"
    lines = [f"Seen on the owner's PC {who}: **{finding['count']} times** between {clock(finding['first'])} and "
             f"{clock(finding['last'])} (the PC's time)" + (f"; the player is now at {commit[:12]}" if commit else "") + ".",
             ""]
    if finding["unit"]:
        lines += [f"Worst {_number(finding['worst'], finding['unit'])}, median {_number(finding['median'], finding['unit'])}.", ""]
    lines += [f"**What the listener notices:** {finding['why']}", "", "<details><summary>The log lines</summary>", "",
              "```", *finding["excerpts"], "```", "", "</details>", ""]
    return "\n".join(lines)


def body(finding, commit="", mode="listen", before=None):
    head = f"#{before} was closed as fixed, and this happened again.\n\n" if before else ""
    return (head + told(finding, commit, mode) +
            "Found by the live self-test on the owner's PC (tests/soak/README.md). The log lines leave out titles, "
            "artists and video ids. A fix makes this stop happening in the player's own measurements; if the rule "
            "is what is wrong, the fix changes `tests/soak/rules.py` and says why.\n\n" + mark(finding["key"]) + "\n")


def _when(text):
    try:
        return datetime.datetime.fromisoformat((text or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _after(finding, t):
    return sum(1 for when in finding.get("times") or [finding["last"]] if when > t)


def plan(findings, issues, told_at, now, commit="", mode="listen", limit=NEW_ISSUES_PER_RUN, known=None):
    """What to do with each finding. `issues`: the bot's issues and the ones `known` names, as the REST API gives
    them, each with `comments_list` for an open one; `told_at`: {key: time the finding was last told, from the
    watcher's state}; `known`: {key: number of a person's issue that covers it} (rules.KNOWN).
    Actions: open (a new issue), comment (on its open issue), quiet, wait (beyond the limit)."""
    actions, opened, known = [], 0, rules.KNOWN if known is None else known
    for finding in findings:
        marked = [i for i in issues if mark(finding["key"]) in (i.get("body") or "")
                  or i.get("number") == known.get(finding["key"])]
        issue = next((i for i in marked if i.get("state") == "open"), None)
        closed = sorted((i for i in marked if i.get("state") != "open"), key=lambda i: i.get("closed_at") or "",
                        reverse=True)
        if issue:
            last = max([_when(c.get("created_at")) or 0 for c in issue.get("comments_list") or []] +
                       [_when(issue.get("created_at")) or 0, told_at.get(finding["key"], 0)])
            if now - last < QUIET_HOURS * 3600 or finding["last"] <= last:
                actions.append({"do": "quiet", "key": finding["key"], "number": issue["number"]})
            else:
                actions.append({"do": "comment", "key": finding["key"], "number": issue["number"],
                                "body": "Seen again.\n\n" + f"**{finding['title']}** (`{finding['key']}`)\n\n" + told(finding, commit, mode)})
        elif closed and (closed[0].get("state_reason") or "") in QUIET_REASONS:
            actions.append({"do": "quiet", "key": finding["key"], "number": closed[0]["number"]})
        elif closed and _after(finding, _when(closed[0].get("closed_at")) or 0) < (1 if finding.get("once") else rules.REPEAT):
            # What happened before the fix closed its issue is no new finding: only enough occurrences after it are.
            actions.append({"do": "quiet", "key": finding["key"], "number": closed[0]["number"]})
        elif opened < limit:
            opened += 1
            actions.append({"do": "open", "key": finding["key"], "title": "Live self-test: " + finding["title"],
                            "body": body(finding, commit, mode, closed[0]["number"] if closed else None)})
        else:
            actions.append({"do": "wait", "key": finding["key"]})
    merged = []
    for action in actions:   # one comment a pass on an issue that several findings point at
        same = next((m for m in merged if action["do"] == m["do"] == "comment" and m["number"] == action["number"]), None)
        if same:
            same["keys"].append(action["key"])
            same["body"] += "\n" + action["body"].split("\n\n", 1)[1]
        else:
            merged.append(dict(action, keys=[action["key"]]))
    return merged


def _get(path):
    request = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}",
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": "adhd-player-soak"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


def read_issues(bot_login, known=None):
    """The bot's soak-finding issues and the issues `known` names, open and closed, with the comments of the open
    ones (public, no token)."""
    found = [_get(f"issues/{number}") for number in sorted(set((rules.KNOWN if known is None else known).values()))]
    for page in range(1, 6):
        batch = _get(f"issues?state=all&creator={urllib.request.quote(bot_login)}&per_page=100&page={page}")
        found += [i for i in batch if "pull_request" not in i and f"<!-- {LABEL}: " in (i.get("body") or "")
                  and i["number"] not in {f["number"] for f in found}]
        if len(batch) < 100:
            break
    for issue in found:
        if issue["state"] == "open" and issue.get("comments"):
            issue["comments_list"] = _get(f"issues/{issue['number']}/comments?per_page=100")
    return found


def file(action, bot, python, scratch):
    """Carry out an open or comment action through the workspace bot; returns what the bot printed."""
    path = scratch / f"soak-{'-'.join(action['keys'])[:80]}.md"
    if action["do"] == "open":
        path.write_text(action["title"] + "\n\n" + action["body"], encoding="utf-8")
        args = ["issue", REPO, "--file", str(path)]
    else:
        path.write_text(action["body"], encoding="utf-8")
        args = ["comment", REPO, str(action["number"]), "--body-file", str(path)]
    done = subprocess.run([python, "-X", "utf8", "-B", str(bot), *args], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"the bot failed: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()
