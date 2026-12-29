"""Keep personal data out of what a pull request adds to GitHub.

The repository is meant to be public. A mass scraper reads commit authors, commit
messages and file contents, so this check fails a pull request when:

- a commit's author or committer email is not a noreply address;
- a commit message or an added line holds a personal email address, a Windows
  user-profile path (C:/Users/<name>), or a link to a private ChatGPT/Claude chat, Claude artifact or
  project, or Claude Code session.

Placeholders such as C:/Users/<user> or %USERPROFILE% pass. A URL's user part
(https://user@host) is not an email. What a machine cannot judge (account
names, other projects, quoted personal remarks) is left to the AGENTS.md rule
and the reviewer.

Run by .github/workflows/privacy.yml; locally:
    python .github/scripts/check_privacy.py BASE_REF [HEAD_REF]
"""

import re
import subprocess
import sys

NOREPLY = re.compile(r"(?i)(@users\.noreply\.github\.com|^noreply@github\.com|^noreply@anthropic\.com)$")
EMAIL = re.compile(r"(?<![\w.:/+%-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
ALLOWED_EMAIL = re.compile(
    r"(?i)(@users\.noreply\.github\.com|^noreply@[\w.-]+|@example\.(com|org|net)|\.invalid|\.test|^git@github\.com)$"
)
USER_PATH = re.compile(
    r"(?i)\b[A-Z]:(?:\\\\|\\|/)+Users(?:\\\\|\\|/)+"
    r"(?![<%${]|(?:public|default|all users|user|username|you|name|example)(?:\\|/|$|[\s\"'`)]))"
    r"[^\\/\s\"'`)]+"
)
PRIVATE_CHAT = re.compile(
    r"(?i)\b(?:chatgpt\.com|chat\.openai\.com)/(?:c|share|g)/|\bclaude\.ai/(?:chat|share|code|artifacts?|projects?)/"
)


def findings(text):
    """What in one piece of text would leak: a list of (kind, match)."""
    found = []
    for match in EMAIL.finditer(text):
        if not ALLOWED_EMAIL.search(match.group(0)):
            found.append(("personal email", match.group(0)))
    found += [("user-profile path", m.group(0)) for m in USER_PATH.finditer(text)]
    found += [("private chat link", m.group(0)) for m in PRIVATE_CHAT.finditer(text)]
    return found


def git(*args):
    return subprocess.run(("git",) + args, check=True, capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def check_commits(base, head):
    errors = []
    log = git("log", "--format=%H%x1f%ae%x1f%ce%x1f%B%x1e", f"{base}..{head}")
    for record in filter(str.strip, log.split("\x1e")):
        sha, author, committer, message = record.strip("\n").split("\x1f", 3)
        for role, email in (("author", author), ("committer", committer)):
            if not NOREPLY.search(email):
                errors.append(f"commit {sha[:7]}: {role} email is not a noreply address "
                              "(use <id>+<login>@users.noreply.github.com)")
        for kind, _ in findings(message):
            errors.append(f"commit {sha[:7]}: message holds a {kind}")
    return errors


def check_added_lines(base, head):
    errors = []
    diff = git("diff", "--unified=0", "--no-color", "--no-ext-diff", f"{base}...{head}")
    path, line, added = None, 0, 0
    for row in diff.splitlines():
        if added and row.startswith("+"):
            # An added line whose text starts with "++ " looks like a "+++ " file header, so inside a
            # hunk the rows are counted from its @@ header instead of judged by their prefix.
            if path:
                for kind, _ in findings(row[1:]):
                    errors.append(f"::error file={path},line={line}::{kind} in an added line")
            line += 1
            added -= 1
        elif row.startswith("+++ "):
            path = row[6:] if row.startswith("+++ b/") else None
        elif row.startswith("@@"):
            hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", row)
            line, added = int(hunk.group(1)), int(hunk.group(2) or 1)
    return errors


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    base, head = argv[1], argv[2] if len(argv) > 2 else "HEAD"
    errors = check_commits(base, head) + check_added_lines(base, head)
    for error in errors:
        print(error)
    if errors:
        print("Personal data must not reach GitHub (AGENTS.md, 'Nothing personal on GitHub'). "
              "Rewrite the commits or lines above.")
        return 1
    print("No personal data found in the commits and added lines.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
