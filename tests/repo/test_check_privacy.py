"""Issue #180: the Privacy check catches personal data in what a PR adds, offline.

Personal-looking samples are assembled from pieces so that this file itself
passes the check.
"""

import importlib.util
import os
import subprocess
import tempfile
import unittest

from tests.paths import ROOT

HERE = str(ROOT)
SPEC = importlib.util.spec_from_file_location("check_privacy", os.path.join(HERE, ".github", "scripts", "check_privacy.py"))
check_privacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_privacy)

AT = "@"
PERSONAL = "someone" + AT + "gmail.com"
NOREPLY = "1+login" + AT + "users.noreply.github.com"
WIN_PATH = "C:" + "/Users/" + "Someone/Desktop/player"
CHAT = "https://chatgpt.com" + "/c/6aef135c-0000"


def kinds(text):
    return [kind for kind, _ in check_privacy.findings(text)]


class Findings(unittest.TestCase):
    def test_personal_data_is_found(self):
        self.assertEqual(kinds(f"mail {PERSONAL} now"), ["personal email"])
        self.assertEqual(kinds(f"live player at {WIN_PATH}"), ["user-profile path"])
        self.assertEqual(kinds(WIN_PATH.replace("/", "\\")), ["user-profile path"])
        self.assertEqual(kinds(WIN_PATH.replace("/", "\\\\")), ["user-profile path"])
        self.assertEqual(kinds(f"see [chat]({CHAT})"), ["private chat link"])
        self.assertEqual(kinds("https://claude.ai" + "/share/abc"), ["private chat link"])
        self.assertEqual(kinds("Claude-Session: https://claude.ai" + "/code/session_01abc"), ["private chat link"])
        self.assertEqual(kinds("[thread](https://claude.ai" + "/code/project/chan_01x?thread=cmsg_01y)"), ["private chat link"])

    def test_claude_artifact_and_project_links_are_found(self):
        # Issue #155: these private Claude pages passed before.
        self.assertEqual(kinds("see the [plan](https://claude.ai" + "/artifact/0f1e2d3c)"), ["private chat link"])
        self.assertEqual(kinds("https://claude.ai" + "/project/0a1b2c3d-0000"), ["private chat link"])
        self.assertEqual(kinds("https://claude.ai" + "/projects/0a1b2c3d-0000"), ["private chat link"])

    def test_safe_text_passes(self):
        for text in (
            f"Co-authored-by: Bot <{NOREPLY}>",
            "Co-Authored-By: Claude <noreply" + AT + "anthropic.com>",
            "https://user" + AT + "soundcloud.com/song",
            "write to a" + AT + "example.com",
            "C:" + "/Users/<user>/AppData",
            "C:" + "\\Users\\%USERNAME%\\AppData",
            "C:" + "/Users/Public/Music",
            "git clone git" + AT + "github.com:owner/repo.git",
        ):
            self.assertEqual(kinds(text), [], text)


class HeaderPath(unittest.TestCase):
    def test_header_names_are_read_as_git_writes_them(self):
        # Issue #251: quoted, octal-escaped (core.quotePath=true) and tab-terminated names.
        self.assertEqual(check_privacy.header_path("b/notes.md"), "notes.md")
        self.assertEqual(check_privacy.header_path("b/my notes.md\t"), "my notes.md")
        self.assertEqual(check_privacy.header_path('"b/say \\"hi\\".md"\t'), 'say "hi".md')
        self.assertEqual(check_privacy.header_path('"b/\\321\\217.md"'), "\u044f.md")
        self.assertEqual(check_privacy.header_path('"b/a\\\\b\\tc.md"'), "a\\b\tc.md")
        self.assertIsNone(check_privacy.header_path("/dev/null"))


class AgainstARepository(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.git("init", "-q", "-b", "main")
        self.commit("readme.md", "start\n", NOREPLY)
        self.git("branch", "base")

    def git(self, *args, email=NOREPLY):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_COMMITTER_NAME="t",
                   GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email)
        return subprocess.run(("git",) + args, cwd=self.dir.name, env=env, check=True, capture_output=True, text=True)

    def commit(self, name, text, email, message="change"):
        with open(os.path.join(self.dir.name, name), "w", encoding="utf-8") as f:
            f.write(text)
        self.git("add", name, email=email)
        self.git("commit", "-q", "-m", message, email=email)

    def run_check(self):
        cwd = os.getcwd()
        os.chdir(self.dir.name)
        try:
            return check_privacy.check_commits("base", "HEAD") + check_privacy.check_added_lines("base", "HEAD")
        finally:
            os.chdir(cwd)

    def test_clean_change_passes(self):
        self.commit("notes.md", "the player keeps playing\n", NOREPLY)
        self.assertEqual(self.run_check(), [])

    def test_personal_author_fails(self):
        self.commit("notes.md", "fine\n", PERSONAL)
        errors = self.run_check()
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("not a noreply address" in e for e in errors))

    def test_added_line_and_message_fail(self):
        self.commit("notes.md", f"one\nrun from {WIN_PATH}\n", NOREPLY, message=f"from {CHAT}")
        errors = self.run_check()
        self.assertIn("::error file=notes.md,line=2::user-profile path in an added line", errors)
        self.assertTrue(any("message holds a private chat link" in e for e in errors))

    def test_line_starting_with_plus_plus_does_not_hide_the_rest_of_the_file(self):
        # Issue #155: the diff row of an added "++ counter" line reads "+++ counter", which the check took
        # for a file header, so it stopped reading that file. A new file and an edited one, both with
        # personal data after such a line.
        self.commit("start.md", f"++ counter\nmail {PERSONAL}\n", NOREPLY)
        self.commit("readme.md", f"start\n++ total\nrun from {WIN_PATH}\n", NOREPLY)
        self.assertEqual(sorted(self.run_check()), [
            "::error file=readme.md,line=3::user-profile path in an added line",
            "::error file=start.md,line=2::personal email in an added line",
        ])

    def test_line_breaks_git_does_not_count_do_not_hide_the_rest_of_the_line(self):
        # Issue #251: git counts lines by "\n" only, but str.splitlines() also breaks on a form feed,
        # a lone CR and U+2028, so the text after one was read as a new row without its "+" and skipped.
        self.commit("breaks.md", f"page\fmail {PERSONAL}\nold\rrun from {WIN_PATH}\nsep\u2028see {CHAT}\n",
                    NOREPLY)
        self.assertEqual(self.run_check(), [
            "::error file=breaks.md,line=1::personal email in an added line",
            "::error file=breaks.md,line=2::user-profile path in an added line",
            "::error file=breaks.md,line=3::private chat link in an added line",
        ])

    def test_file_whose_name_git_quotes_is_checked(self):
        # Issue #251: git quotes a non-ASCII name in the "+++" header by default, and the check then had
        # no path for the file and skipped all of it. A name with a space gets a trailing tab instead,
        # and a name with a double quote stays quoted even with core.quotePath=false.
        names = ["заметки.md", "my notes.md"]
        if os.name != "nt":   # Windows cannot name a file with a quote in it
            names.append('say "hi".md')
        for name in names:
            with self.subTest(name=name):
                self.git("reset", "-q", "--hard", "base")
                self.commit(name, f"start\nmail {PERSONAL}\n", NOREPLY)
                self.assertEqual(self.run_check(), [f"::error file={name},line=2::personal email in an added line"])

    def test_removed_line_is_not_reported(self):
        self.commit("old.md", f"{PERSONAL}\n", NOREPLY)
        self.git("branch", "-f", "base")
        self.commit("old.md", "cleaned\n", NOREPLY)
        self.assertEqual(self.run_check(), [])


if __name__ == "__main__":
    unittest.main()
