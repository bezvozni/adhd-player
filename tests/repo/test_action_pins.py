"""Every third-party action in the workflows is pinned to a full commit SHA (#183).

A tag such as `@v1` can be moved by the action's owner at any time, and the next run then executes whatever code the
tag points to, on every pull request, push and scheduled run. A 40-hex commit SHA cannot be moved. So a `uses:` of an
action or reusable workflow from another owner must end in `@<40 hex>`, and a trailing comment such as `# v1` must say
which release the SHA is. To move to a newer release, look up the commit its tag points to (`git ls-remote
https://github.com/<owner>/<repo> refs/tags/<tag>`; for an annotated tag take the `^{}` line) and replace the SHA and
the comment together.

Actions owned by GitHub itself (`actions/*`, `github/*`) may stay on their release tags (`actions/checkout@v4`):
they come from the same vendor as the runner, and pinning them too would be a separate decision. A local action
(`./path`) runs code of this repository and needs no pin. A `docker://` image must be pinned by its `@sha256:` digest.

The workflows are read without PyYAML (it is not in requirements.txt): every line whose first key is `uses:`, with or
without a leading `- `, is checked, with its trailing comment.
"""

import re
import unittest

from tests.paths import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"
GITHUB_OWNERS = {"actions", "github"}
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<value>[^#\s]+)(?:\s+#(?P<comment>.*))?")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def read_uses(line):
    """The `uses:` value of a workflow line and its trailing comment (None when it has none), or None."""
    match = USES.match(line)
    if not match:
        return None
    return match.group("value"), (match.group("comment") or "").strip() or None


def unpinned(value, comment=None):
    """Why the `uses:` value, with its trailing comment, is not acceptable, or None when it is."""
    value = value.strip("'\"")
    if value.startswith("./"):
        return None
    if value.startswith("docker://"):
        return None if DIGEST.search(value) else "a docker image needs an @sha256: digest"
    name, at, ref = value.partition("@")
    if not at:
        return "no @ref"
    if name.split("/", 1)[0] in GITHUB_OWNERS:
        return None
    if SHA.fullmatch(ref):
        return None if comment else "a commit pin needs its tag in a trailing comment, such as # v1"
    return "a third-party action must be pinned to a full 40-hex commit SHA, with the tag in a trailing comment"


def workflow_uses():
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            uses = read_uses(line)
            if uses:
                yield (f"{path.relative_to(ROOT).as_posix()}:{number}", *uses)


class ActionPinsTest(unittest.TestCase):
    def test_rule_examples(self):
        self.assertIsNone(unpinned("actions/checkout@v4"))
        self.assertIsNone(unpinned("github/codeql-action/init@v3"))
        self.assertIsNone(unpinned("./.github/actions/local"))
        self.assertIsNone(unpinned("LABSN/sound-ci-helpers@" + "0" * 40, "v1"))
        self.assertIsNone(unpinned("'owner/repo/.github/workflows/x.yml@" + "a" * 40 + "'", "v2.1.0"))
        self.assertIsNone(unpinned("docker://alpine@sha256:" + "b" * 64))
        self.assertIsNotNone(unpinned("LABSN/sound-ci-helpers@v1"))
        self.assertIsNotNone(unpinned("owner/repo@main"))
        self.assertIsNotNone(unpinned("owner/repo@" + "0" * 39))
        self.assertIsNotNone(unpinned("owner/repo@" + "A" * 40))
        self.assertIsNotNone(unpinned("owner/repo"))
        self.assertIsNotNone(unpinned("docker://alpine:3"))
        self.assertIsNotNone(unpinned("LABSN/sound-ci-helpers@" + "0" * 40))

    def test_line_reader(self):
        self.assertEqual(read_uses("      - uses: actions/checkout@v4"), ("actions/checkout@v4", None))
        self.assertEqual(read_uses("        uses: a/b@" + "c" * 40 + "  # v1"), ("a/b@" + "c" * 40, "v1"))
        self.assertEqual(read_uses("        uses: a/b@" + "c" * 40 + " #"), ("a/b@" + "c" * 40, None))
        self.assertIsNone(read_uses("      # uses: a/b@v1"))

    def test_third_party_actions_are_pinned_to_a_commit(self):
        found = list(workflow_uses())
        self.assertTrue(found, f"no uses: lines found under {WORKFLOWS.relative_to(ROOT).as_posix()}")
        problems = [f"{where}: {value}: {why}" for where, value, comment in found if (why := unpinned(value, comment))]
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
