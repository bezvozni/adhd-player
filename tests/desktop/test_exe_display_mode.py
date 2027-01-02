"""The tray's «Вид окна» (#564): the shell and the page agree on the modes, the word the page reads before it loads,
and the window message that carries a change. These read the sources, so they run on every OS."""
import re
import unittest

from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"


class DisplayMode(unittest.TestCase):
    def setUp(self):
        self.shell = (EXE / "Shell.cs").read_text(encoding="utf-8")
        self.page = (ROOT / "player.html").read_text(encoding="utf-8")

    def test_the_shell_and_the_page_know_the_same_modes(self):
        shell = re.findall(r'"(\w+)"', re.search(r"DisplayModes = \{(.*?)\};", self.shell).group(1))
        page = re.findall(r"'(\w+)'", re.search(r"const DISPLAY_MODES=\[(.*?)\];", self.page).group(1))
        self.assertEqual(shell, page)
        self.assertEqual(shell[0], "auto", "an unknown or missing choice reads as the first: automatic")
        for mode in shell:
            self.assertIn('new[] { "%s", ' % mode, self.shell, "the tray offers " + mode)

    def test_the_page_is_told_before_it_loads(self):
        told = self.shell.index("AddScriptToExecuteOnDocumentCreatedAsync(DisplayScript(DisplayMode))")
        self.assertLess(told, self.shell.index("core.Navigate(Program.PlayerUrl)"))
        self.assertIn('return "window.ADHD_DISPLAY_MODE = \\"" + mode + "\\";";', self.shell)
        self.assertIn("let displayMode=DISPLAY_MODES.includes(globalThis.ADHD_DISPLAY_MODE)?globalThis.ADHD_DISPLAY_MODE:'auto';",
                      self.page)

    def test_a_change_goes_to_the_page_as_a_window_message(self):
        self.assertIn('PostKeyCommand("{\\"via\\":\\"window\\",\\"cmd\\":\\"display\\",\\"mode\\":\\"" + mode + "\\"}");', self.shell)
        self.assertIn("if(c.cmd==='display'){ setDisplayMode(c.mode); return }", self.page)


if __name__ == "__main__":
    unittest.main()
