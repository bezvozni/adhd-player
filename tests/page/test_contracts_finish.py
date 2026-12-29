"""The page contracts fail when their chain of tests stops before the end (issue #154).

All tests in test_player.cjs run as one promise chain. A test that awaits a promise that never settles used to
let node exit 0 with nothing printed, so CI stayed green while the rest of the tests never ran.
"""

import shutil
import subprocess
import unittest

from tests.paths import ROOT

PAGE = ROOT / "tests" / "page"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "needs node; the Tests workflow runs the page contracts in its own job")
class TestContractsFinish(unittest.TestCase):
    def test_a_test_that_never_finishes_fails_the_run(self):
        source = (PAGE / "test_player.cjs").read_text(encoding="utf-8")
        chain = "}).then(async ()=>{\n"
        self.assertEqual(source.count(chain), 1, "the chain of tests has changed: put the hang into its first step")
        hung = source.replace(chain, chain + "  await new Promise(()=>{});\n")
        # Read from stdin inside tests/page, the script finds player.html and ui/ as it does when run from its file.
        result = subprocess.run([NODE, "-"], input=hung, cwd=PAGE, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=60)
        self.assertNotIn("Browser contracts passed", result.stdout)
        self.assertIn("Browser contracts did not finish", result.stderr)
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
