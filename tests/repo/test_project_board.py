import copy
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from unittest.mock import patch

import project_board as pb


def seed_row(key, status="Todo", agent=None):
    row = {"key": key, "title": "A listener's wish", "body": "Acceptance evidence", "status": status}
    if status == "In Progress":
        row["agent"] = agent or "grok/1"
    elif agent:
        row["agent"] = agent
    return row


def project_item(number, key=None, *, kind="DraftIssue", status="Todo", archived=False, agent=None):
    item = {
        "id": f"item-{number}", "fullDatabaseId": number, "isArchived": archived,
        "status": {"name": status} if status else None,
        "content": {
            "__typename": kind, "id": f"content-{number}", "title": f"Human title {number}",
            "body": f"<!-- music-that-works:{key} -->\n\nHandwritten note" if key else "Different team",
        },
    }
    if agent:
        item["agent"] = {"text": agent}
    return item


def repository_issue(number, key=None):
    issue = project_item(number, key, kind="Issue")["content"]
    issue.update(repository={"nameWithOwner": "fixture/music"}, url=f"https://github.com/fixture/music/issues/{number}")
    return issue


class FakeProject:
    """Stateful GraphQL fixture. Mutations apply before a simulated lost response."""

    def __init__(self, *items):
        self.items = list(items)
        self.owner = "fixture"
        self.options = {"Todo": "opt-29", "In Progress": "opt-43", "Done": "opt-71"}
        self.project = {
            "id": "p-7", "title": "Fixture", "number": 7, "public": False, "closed": False,
            "url": "https://github.com/users/fixture/projects/7",
            "status": {"id": "field-89", "options": [{"id": i, "name": n} for n, i in self.options.items()]},
            "agentField": {"id": "field-agent"},
        }
        self.mutations = []
        self.reads = []
        self.lose_response = None
        self.repo = {"id": "repo-5", "nameWithOwner": "fixture/music", "isPrivate": True,
                     "hasIssuesEnabled": True, "isArchived": False}
        self.issues = []
        self.issue_reads = []

    def open(self, **kwargs):
        kwargs.setdefault("drafts", not kwargs.get("repository"))
        return pb.Board("fixture", 7, "Fixture", api=self, **kwargs)

    def manual_issue(self, number, *, key=None, status="Todo", archived=False, attached=True, repo="fixture/music", agent=None):
        issue = repository_issue(number, key)
        issue["repository"] = {"nameWithOwner": repo}
        issue["url"] = f"https://github.com/{repo}/issues/{number}"
        if repo == self.repo["nameWithOwner"]:
            self.issues.append(issue)
        if attached:
            item = project_item(number, status=status, archived=archived, agent=agent)
            item["content"] = issue
            self.items.append(item)
        return issue

    def __call__(self, query, **variables):
        if query == getattr(pb, "READ_ITEM", None):
            item = next((i for i in self.items if i["id"] == variables["id"]), None)
            project = {k: self.project[k] for k in ("id", "public", "closed")}
            return copy.deepcopy({"node": dict(item, project=project) if item else None})
        if query == pb.PAGE:
            self.reads.append(variables["after"])
            start = int(variables["after"] or 0)
            # Two records per page, including on boards containing foreign cards.
            nodes = self.items[start:start + 2]
            end = start + len(nodes)
            page = {"hasNextPage": end < len(self.items), "endCursor": str(end) if nodes else None}
            project = dict(self.project, items={"nodes": nodes, "pageInfo": page})
            return copy.deepcopy({"user": {"login": self.owner, "projectV2": project}})
        if query == pb.REPO_PAGE:
            start = int(variables["after"] or 0)
            self.issue_reads.append(start)
            nodes = self.issues[start:start + 2]
            end = start + len(nodes)
            page = {"hasNextPage": end < len(self.issues), "endCursor": str(end) if nodes else None}
            return copy.deepcopy({"repository": dict(self.repo, issues={"nodes": nodes, "pageInfo": page})})
        values = variables["input"]
        self.mutations.append((query, values))
        if query == pb.CREATE:
            item = project_item(100 + len(self.items), status=None)
            item["content"].update(title=values["title"], body=values["body"])
            self.items.append(item)
            result = {"addProjectV2DraftIssue": {"projectItem": item}}
        elif query == pb.SET_STATUS:
            item = next(i for i in self.items if i["id"] == values["itemId"])
            option = values["value"]["singleSelectOptionId"]
            item["status"] = {"name": next(n for n, i in self.options.items() if i == option)}
            result = {"updateProjectV2ItemFieldValue": {"projectV2Item": item}}
        elif query == pb.SET_AGENT:
            item = next(i for i in self.items if i["id"] == values["itemId"])
            item["agent"] = {"text": values["value"]["text"]}
            result = {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"], "agent": item["agent"]}}}
        elif query == pb.CLEAR_AGENT:
            item = next(i for i in self.items if i["id"] == values["itemId"])
            item["agent"] = None
            result = {"clearProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"], "agent": None}}}
        elif query == pb.EDIT:
            draft = next(i["content"] for i in self.items if i["content"]["id"] == values["draftIssueId"])
            draft.update({k: v for k, v in values.items() if k in ("body", "title")})
            result = {"updateProjectV2DraftIssue": {"draftIssue": draft}}
        elif query == pb.CREATE_ISSUE:
            issue = {"__typename": "Issue", "id": f"issue-{len(self.issues) + 1}", "title": values["title"],
                     "body": values["body"], "repository": {"nameWithOwner": self.repo["nameWithOwner"]},
                     "url": f"https://github.com/fixture/music/issues/{len(self.issues) + 1}"}
            self.issues.append(issue)
            result = {"createIssue": {"issue": issue}}
        elif query == pb.ATTACH_ISSUE:
            issue = next(i for i in self.issues if i["id"] == values["contentId"])
            item = project_item(300 + len(self.items), status=None)
            item["content"] = issue
            self.items.append(item)
            result = {"addProjectV2ItemById": {"item": item}}
        elif query == pb.EDIT_ISSUE:
            issue = next(i for i in self.issues if i["id"] == values["id"])
            issue.update({k: v for k, v in values.items() if k in ("body", "title")})
            result = {"updateIssue": {"issue": issue}}
        else:
            raise AssertionError(f"Unexpected GraphQL query: {query}")
        if self.lose_response == query:
            self.lose_response = None
            raise OSError("simulated interruption after GitHub accepted the mutation")
        return copy.deepcopy(result)


class BoardTests(unittest.TestCase):
    def test_listing_covers_all_pages_and_only_identifies_marked_music_cards(self):
        foreign = project_item(1, kind="PullRequest", status="In Progress")
        legacy = project_item(2)
        legacy["content"]["title"] = "Music That Works · M09 · Manually created"
        remote = FakeProject(foreign, legacy, project_item(3, "M10", archived=True), project_item(4, "M02"))
        result = remote.open().listing()
        self.assertEqual(remote.reads, [None, "2"])
        self.assertEqual([card["key"] for card in result["cards"]], ["M02", "M10"])
        self.assertTrue(result["cards"][1]["archived"])
        self.assertEqual(result["conflicts"], ["M09"])
        self.assertEqual(result["statuses"], ["Todo", "In Progress", "Done"])
        self.assertFalse(remote.mutations)

    def test_incorrect_identity_or_visibility_prevents_changes(self):
        for field, value in [("number", 4), ("title", "Other"), ("public", True), ("closed", True), ("status", None)]:
            with self.subTest(field=field):
                remote = FakeProject()
                remote.project[field] = value
                with self.assertRaises(pb.BoardError):
                    remote.open()
                self.assertFalse(remote.mutations)
        remote = FakeProject()
        remote.owner = "an-unrelated-user"
        with self.assertRaises(pb.BoardError):
            remote.open()

    def test_ambiguous_title_key_and_duplicate_marker_are_never_mutated(self):
        mismatch = project_item(1, "M02")
        mismatch["content"]["title"] = "Music That Works · M01 · Different key"
        remote = FakeProject(mismatch, project_item(2, "M03"), project_item(3, "M03"))
        board = remote.open()
        for key in ["M01", "M02", "M03"]:
            with self.assertRaises(pb.BoardError):
                board.seed([seed_row(key)])
            with self.assertRaises(pb.BoardError):
                board.note(key, "Should never be sent")
        self.assertFalse(remote.mutations)

    def test_archived_cards_are_not_recreated_or_modified(self):
        remote = FakeProject(project_item(1, "M01", archived=True))
        board = remote.open()
        board.seed([seed_row("M01", "Done")])
        with self.assertRaises(pb.BoardError):
            board.move("M01", "Done")
        with self.assertRaises(pb.BoardError):
            board.note("M01", "Unsafe edit")
        self.assertFalse(remote.mutations)

    def test_seed_checks_every_row_before_creating_any_card(self):
        for bad in [seed_row("M01"), seed_row("M03", "Unknown"), seed_row("M!"),
                    dict(seed_row("M03"), title=""), dict(seed_row("M03"), body="<!-- music-that-works:M33 -->")]:
            with self.subTest(bad=bad):
                remote = FakeProject()
                with self.assertRaises(pb.BoardError):
                    remote.open().seed([seed_row("M01"), bad])
                self.assertFalse(remote.mutations)

    def test_one_in_progress_card_per_agent(self):
        remote = FakeProject(project_item(1, "M01", status="In Progress", agent="claude/1"), project_item(2, "M02"))
        board = remote.open()
        board.move("M01", "In Progress", agent="claude/1")
        with self.assertRaises(pb.BoardError):
            board.move("M02", "In Progress", agent="claude/1")
        with self.assertRaises(pb.BoardError):
            board.move("M02", "In Progress")
        self.assertFalse(remote.mutations)
        second = board.move("M02", "In Progress", agent="cursor/2")
        self.assertEqual((second.status, second.agent), ("In Progress", "cursor/2"))
        board.move("M02", "Todo")
        self.assertIsNone(board.lookup("M02").agent)
        with self.assertRaises(pb.BoardError):
            board.seed([seed_row("M03"), seed_row("M04", "In Progress", agent="claude/1")])
        remote = FakeProject()
        with self.assertRaises(pb.BoardError):
            remote.open().seed([
                seed_row("M01", "In Progress", agent="grok/1"),
                seed_row("M02", "In Progress", agent="grok/1"),
            ])
        self.assertFalse(remote.mutations)
        cards = remote.open().seed([
            seed_row("M01", "In Progress", agent="claude/1"),
            seed_row("M02", "In Progress", agent="cursor/2"),
        ])
        self.assertEqual([card.agent for card in cards], ["claude/1", "cursor/2"])

    def test_status_uses_live_ids_and_repeated_note_and_move_are_idempotent(self):
        remote = FakeProject(project_item(1, kind="PullRequest", status="In Progress"),
                             project_item(2, "M03", archived=True, status="In Progress"), project_item(3, "M01"))
        board = remote.open()
        board.move("M01", "In Progress", agent="grok/1")
        board.note("M01", "Evidence\nsecond line")
        before = list(remote.mutations)
        reloaded = remote.open()
        reloaded.move("M01", "In Progress", agent="grok/1")
        reloaded.note("M01", "Evidence\nsecond line")
        self.assertEqual(remote.mutations, before)
        self.assertEqual(before[0][1], {"projectId": "p-7", "fieldId": "field-89", "itemId": "item-3",
                                        "value": {"singleSelectOptionId": "opt-43"}})
        self.assertEqual(remote.items[-1]["content"]["body"],
                         "<!-- music-that-works:M01 -->\n\nHandwritten note\n\nEvidence\nsecond line")

    def test_same_manifest_preserves_manual_status_title_and_body(self):
        remote = FakeProject()
        manifest = [seed_row("M01", "Todo")]
        remote.open().seed(manifest)
        item, = remote.items
        item["content"].update(title="Human renamed this", body="Written by hand\n\n<!-- music-that-works:M01 -->")
        item["status"] = {"name": "Done"}
        count = len(remote.mutations)
        card, = remote.open().seed(manifest)
        self.assertEqual(len(remote.mutations), count)
        self.assertEqual((card.title, card.status, card.body), ("Human renamed this", "Done", item["content"]["body"]))

    def test_retry_after_any_partial_draft_creation_completes_same_item(self):
        for interrupted in (pb.CREATE, pb.SET_STATUS, pb.EDIT):
            with self.subTest(interrupted=interrupted.split("(")[0]):
                remote = FakeProject()
                remote.lose_response = interrupted
                manifest = [seed_row("M01", "In Progress")]
                with self.assertRaises(OSError):
                    remote.open().seed(manifest)
                card, = remote.open().seed(manifest)
                self.assertEqual(len(remote.items), 1)
                self.assertEqual((card.status, card.title), ("In Progress", f"{pb.PREFIX}M01 · A listener's wish"))
                count = len(remote.mutations)
                remote.open().seed(manifest)
                self.assertEqual(len(remote.mutations), count)

    def test_cli_link_pr_appends_once(self):
        remote = FakeProject(project_item(1, "M01"))
        url = "https://github.com/example/repo/pull/42"
        args = ["--owner", "fixture", "--number", "7", "--expect-title", "Fixture", "--drafts", "link-pr", "M01"]
        with patch.object(pb, "Board", return_value=remote.open()), patch.object(pb, "writer_lock", nullcontext):
            for provided in (url + "/", url):
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    self.assertEqual(pb.main(args + [provided]), 0)
                self.assertIn(url, json.loads(buffer.getvalue())["body"])
        self.assertEqual(remote.items[0]["content"]["body"].count(url), 1)

    def test_new_checkout_needs_an_explicit_binding_and_does_not_contact_github(self):
        with tempfile.TemporaryDirectory(dir=pb.HERE) as checkout, patch.object(pb, "HERE", Path(checkout)):
            with patch.object(pb, "Board") as open_board, redirect_stderr(io.StringIO()):
                self.assertEqual(pb.main(["add", "M01", "wish", "--body", "evidence"]), 1)
                open_board.assert_not_called()

    def test_cli_binding_is_local_and_repo_does_not_follow_an_overridden_project(self):
        with tempfile.TemporaryDirectory(dir=pb.HERE) as checkout, patch.object(pb, "HERE", Path(checkout)):
            cache = Path(checkout) / "cache"
            cache.mkdir()
            binding = {"owner": "fixture", "number": 7, "expect_title": "Fixture", "repository": "fixture/music"}
            (cache / "project-board.json").write_text(json.dumps(binding), encoding="utf-8")
            with patch.object(pb, "Board", return_value=FakeProject().open()) as opened, redirect_stdout(io.StringIO()):
                self.assertEqual(pb.main(["list"]), 0)
                self.assertEqual(opened.call_args.args[:3], ("fixture", 7, "Fixture"))
                self.assertEqual(opened.call_args.args[-1], "fixture/music")
                self.assertEqual(pb.main(["--owner", "fork", "--number", "11", "--expect-title", "Fork", "list"]), 0)
                self.assertEqual(opened.call_args.args[:3], ("fork", 11, "Fork"))
                self.assertIsNone(opened.call_args.args[-1])

    def test_repository_issue_creation_and_attachment_retry(self):
        for interrupted in (pb.CREATE_ISSUE, pb.ATTACH_ISSUE, pb.SET_STATUS, pb.EDIT_ISSUE):
            with self.subTest(interrupted=interrupted.split("(")[0]):
                remote = FakeProject()
                remote.lose_response = interrupted
                manifest = [seed_row("M01", "In Progress")]
                with self.assertRaises(OSError):
                    remote.open(repository="fixture/music").seed(manifest)
                card, = remote.open(repository="fixture/music").seed(manifest)
                self.assertEqual((len(remote.issues), len(remote.items)), (1, 1))
                self.assertEqual((card.status, card.repository, card.url), (
                    "In Progress", "fixture/music", "https://github.com/fixture/music/issues/1"))
                self.assertEqual([v["repositoryId"] for q, v in remote.mutations if q == pb.CREATE_ISSUE], ["repo-5"])
                board = remote.open(repository="fixture/music")
                board.note("M01", "Confirmed evidence")
                self.assertIn("Confirmed evidence", remote.issues[0]["body"])
                remote.issues[0].update(title="Edited by hand", body="<!-- music-that-works:M01 -->\n\nHuman acceptance")
                remote.items[0]["status"] = {"name": "Done"}
                count = len(remote.mutations)
                card, = remote.open(repository="fixture/music").seed(manifest)
                self.assertEqual(len(remote.mutations), count)
                self.assertEqual((card.title, card.status), ("Edited by hand", "Done"))
                self.assertIn("Human acceptance", card.body)

    def test_issue_in_another_repo_is_never_adopted_or_changed(self):
        foreign = project_item(1, "M01", kind="Issue", status="In Progress")
        foreign["content"]["repository"] = {"nameWithOwner": "other/repo"}
        remote = FakeProject(foreign, project_item(2, "M03"))
        before = copy.deepcopy(foreign)
        board = remote.open(repository="fixture/music")
        with self.assertRaises(pb.BoardError):
            board.note("M01", "Should stay local")
        card, = board.seed([seed_row("M01", "In Progress")])
        self.assertEqual((card.repository, card.status), ("fixture/music", "In Progress"))
        self.assertEqual(foreign, before)
        self.assertIsNone(board.lookup("M03").repository)

    def test_repository_identity_visibility_and_issue_settings_checked_before_create(self):
        for field, value in [("nameWithOwner", "other/music"), ("isPrivate", False), ("isPrivate", None),
                             ("isArchived", True), ("hasIssuesEnabled", False)]:
            with self.subTest(field=field, value=value):
                remote = FakeProject()
                remote.repo[field] = value
                with self.assertRaises(pb.BoardError):
                    remote.open(repository="fixture/music").seed([seed_row("M01")])
                self.assertFalse(remote.mutations)

    def test_public_repository_is_read_and_never_written(self):
        remote = FakeProject()
        remote.repo["isPrivate"] = False
        taken = remote.manual_issue(2, status="In Progress")
        waiting = remote.manual_issue(4)
        remote.manual_issue(3, key="M03")
        # An unknown visibility is not treated as either: the board does not open at all.
        remote.repo["isPrivate"] = None
        with self.assertRaises(pb.BoardError) as unknown:
            remote.open(repository="fixture/music")
        self.assertNotEqual(str(unknown.exception), pb.PUBLIC_READ_ONLY)
        remote.repo["isPrivate"] = False
        board = remote.open(repository="fixture/music")
        listing = board.listing()
        self.assertEqual(listing["project"]["write_mode"], "read_only")
        self.assertEqual([(row["url"], row["status"]) for row in listing["inbox"]],
                         [(taken["url"], "In Progress"), (waiting["url"], "Todo")])
        self.assertEqual([card["key"] for card in listing["cards"]], ["M03"])
        before = copy.deepcopy((remote.items, remote.issues))
        for write in [
            lambda: board.seed([seed_row("M05")]), lambda: board.adopt(waiting["url"]),
            lambda: board.move("M03", "Done"), lambda: board.move("M03", "In Progress", agent="grok/1"),
            lambda: board.note("M03", "A checkpoint"),
        ]:
            with self.assertRaises(pb.BoardError) as refused:
                write()
            self.assertEqual(str(refused.exception), pb.PUBLIC_READ_ONLY)
        # Seeding a card that already exists changes nothing, so there is nothing to refuse.
        self.assertEqual([card.status for card in board.seed([seed_row("M03", "Done")])], ["Todo"])
        self.assertFalse(remote.mutations)
        self.assertEqual((remote.items, remote.issues), before)
        # The same board over a private repository still writes.
        remote.repo["isPrivate"] = True
        private = remote.open(repository="fixture/music")
        self.assertEqual(private.listing()["project"]["write_mode"], "issues")
        self.assertEqual(private.move("M03", "Done").status, "Done")

    def test_repository_public_on_any_issue_page_is_never_written(self):
        for pages in ([True, False], [False, True]):
            with self.subTest(is_private_per_page=pages):
                remote = FakeProject()
                for number in (1, 2, 3):
                    remote.manual_issue(number, key=f"M0{number}")
                answers = iter(pages)

                def api(query, **variables):
                    if query == pb.REPO_PAGE:
                        remote.repo["isPrivate"] = next(answers)
                    return remote(query, **variables)

                board = pb.Board("fixture", 7, "Fixture", api=api, repository="fixture/music")
                self.assertEqual(remote.issue_reads, [0, 2])
                self.assertEqual(board.listing()["project"]["write_mode"], "read_only")
                with self.assertRaises(pb.BoardError) as refused:
                    board.move("M01", "Done")
                self.assertEqual(str(refused.exception), pb.PUBLIC_READ_ONLY)
                self.assertFalse(remote.mutations)

    def test_reading_only_refuses_every_mutation_and_passes_every_query(self):
        sent = []
        guarded = pb.reading_only(lambda query, **variables: sent.append(query))
        for mutation in (pb.CREATE, pb.SET_STATUS, pb.SET_AGENT, pb.CLEAR_AGENT, pb.EDIT,
                         pb.CREATE_ISSUE, pb.ATTACH_ISSUE, pb.EDIT_ISSUE):
            with self.assertRaises(pb.BoardError) as refused:
                guarded(mutation, input={})
            self.assertEqual(str(refused.exception), pb.PUBLIC_READ_ONLY)
        for query in (pb.PAGE, pb.READ_ITEM, pb.REPO_PAGE):
            guarded(query)
        self.assertEqual(sent, [pb.PAGE, pb.READ_ITEM, pb.REPO_PAGE])

    def test_repository_issues_alone_never_write_to_a_public_repository(self):
        remote = FakeProject()
        remote.repo["isPrivate"] = False
        issues = pb.RepositoryIssues(remote, "fixture/music")
        with self.assertRaises(pb.BoardError) as refused:
            issues.attach("p-7", "M01", "A wish", "<!-- music-that-works:M01 -->\n\nEvidence")
        self.assertEqual(str(refused.exception), pb.PUBLIC_READ_ONLY)
        self.assertFalse(remote.mutations)

    def test_repo_issue_pages_find_unattached_issue_and_detect_collisions_before_seeding(self):
        remote = FakeProject()
        issue = repository_issue(3, "M03")
        remote.issues = [repository_issue(1), repository_issue(2), issue]
        board = remote.open(repository="fixture/music")
        self.assertEqual(remote.issue_reads, [0, 2])
        card, = board.seed([seed_row("M03")])
        self.assertEqual(card.content_id, issue["id"])
        self.assertEqual(len(remote.issues), 3)
        remote.issues.append(repository_issue(4, "M03"))
        remote.items.clear()
        count = len(remote.mutations)
        with self.assertRaises(pb.BoardError):
            remote.open(repository="fixture/music").seed([seed_row("M02"), seed_row("M03")])
        self.assertEqual(len(remote.mutations), count)

    def test_retry_after_manual_move_of_incomplete_card_keeps_human_status(self):
        remote = FakeProject()
        remote.lose_response = pb.CREATE
        manifest = [seed_row("M01", "In Progress")]
        with self.assertRaises(OSError):
            remote.open().seed(manifest)
        item, = remote.items
        item["status"] = {"name": "Done"}
        card, = remote.open().seed(manifest)
        self.assertEqual(card.status, "Done")
        self.assertEqual(card.title, f"{pb.PREFIX}M01 · A listener's wish")

    def test_transport_passes_graphql_variables_as_json_on_stdin(self):
        value = "Apostrophe ' snow 雪\nsecond line"
        query = "query Example($value: String!) { viewer { login } }"
        result = CompletedProcess([], 0, stdout=b'{"data":{"viewer":{"login":"fixture"}}}', stderr=b"")
        with patch.dict(pb.os.environ, {"GH_BIN": "fixture-gh"}), patch.object(pb.subprocess, "run", return_value=result) as run:
            self.assertEqual(pb.graphql(query, value=value), {"viewer": {"login": "fixture"}})
            args, kwargs = run.call_args
            self.assertEqual(args[0][0], "fixture-gh")
            self.assertNotIn(value, args[0])
            self.assertEqual(args[0][-2:], ["--input", "-"])
            self.assertEqual(json.loads(kwargs["input"]), {"query": query, "variables": {"value": value}})

    def test_inbox_lists_manual_native_issues_on_this_project_and_repository_only(self):
        remote = FakeProject(project_item(1), project_item(2, kind="PullRequest"))
        wanted = remote.manual_issue(11, status="Done")
        wanted.update(title="Крупнее обложку", body="Люблю текст\r\n\r\nс переносом.")
        skipped = [remote.manual_issue(12, archived=True), remote.manual_issue(13, attached=False),
                   remote.manual_issue(14, repo="foreign/music"), remote.manual_issue(15, key="M03")]
        board = remote.open(repository="fixture/music")
        entry, = board.listing()["inbox"]
        self.assertEqual([entry[k] for k in ("title", "body", "url", "status", "repository")],
                         [wanted["title"], wanted["body"], wanted["url"], "Done", "fixture/music"])
        for issue in skipped[:3]:
            with self.subTest(url=issue["url"]), self.assertRaises(pb.BoardError):
                board.adopt(issue["url"])
        self.assertFalse(remote.mutations)
        self.assertFalse(remote.open().listing()["inbox"])

    def test_adopt_allocates_after_all_reserved_keys_and_preserves_latest_human_edits(self):
        remote = FakeProject(project_item(1, "M02", archived=True), project_item(2, "M04", status="Done"))
        remote.manual_issue(12, key="M12", attached=False)
        reservation = remote.manual_issue(14)
        reservation["title"] = "Music That Works · M14 · Handwritten reservation"
        wanted = remote.manual_issue(15)
        board = remote.open(repository="fixture/music")
        # A human uses GitHub after the initial board listing.
        wanted.update(title="Новая версия", body="  Edited by hand\r\n\r\nSecond paragraph.\n")
        remote.items[-1]["status"] = {"name": "Done"}
        card = board.adopt(wanted["url"])
        self.assertEqual((card.key, card.title, card.status),
                         ("M15", f"{pb.PREFIX}M15 · Новая версия", "Done"))
        self.assertEqual(card.body, "<!-- music-that-works:M15 -->\n\n  Edited by hand\r\n\r\nSecond paragraph.\n")
        self.assertEqual(remote.items[-1]["status"], {"name": "Done"})
        self.assertEqual([query for query, _ in remote.mutations], [pb.EDIT_ISSUE])
        for current in (board, remote.open(repository="fixture/music")):
            self.assertEqual(current.adopt(wanted["url"]).key, "M15")
            self.assertNotIn(wanted["url"], [row["url"] for row in current.listing()["inbox"]])
        self.assertEqual(len(remote.mutations), 1)

    def test_conflicting_ownership_and_reserved_title_cannot_be_adopted(self):
        remote = FakeProject(project_item(1, "M04"))
        title_collision = remote.manual_issue(7)
        title_collision["title"] = "Music That Works · M04 · Handwritten"
        markers = remote.manual_issue(8)
        markers["body"] = "<!-- music-that-works:M06 -->\n<!-- music-that-works:M07 -->"
        malformed = remote.manual_issue(9)
        malformed["body"] = "<!-- music-that-works:wrong -->"
        board = remote.open(repository="fixture/music")
        for issue in (title_collision, markers, malformed):
            with self.subTest(issue=issue["url"]), self.assertRaises(pb.BoardError):
                board.adopt(issue["url"])
        self.assertFalse(remote.mutations)

    def test_archived_between_listing_and_adopt_is_left_alone(self):
        remote = FakeProject()
        issue = remote.manual_issue(19)
        board = remote.open(repository="fixture/music")
        self.assertEqual([i["url"] for i in board.listing()["inbox"]], [issue["url"]])
        remote.items[0]["isArchived"] = True
        with self.assertRaises(pb.BoardError):
            board.adopt(issue["url"])
        self.assertFalse(remote.mutations)

    def test_adoption_keeps_pending_second_active_issue_in_inbox(self):
        remote = FakeProject(project_item(1, "M01", status="In Progress"))
        issue = remote.manual_issue(19, status="In Progress")
        before = copy.deepcopy(remote.items)
        board = remote.open(repository="fixture/music")
        with self.assertRaises(pb.BoardError):
            board.adopt(issue["url"])
        self.assertEqual(remote.items, before)
        self.assertEqual([i["url"] for i in board.listing()["inbox"]], [issue["url"]])
        self.assertFalse(remote.mutations)

class WriteBindingTests(unittest.TestCase):
    def setUp(self):
        checkout = self.enterContext(tempfile.TemporaryDirectory(dir=pb.HERE))
        self.enterContext(patch.object(pb, "HERE", Path(checkout)))
        cache = Path(checkout) / "cache"
        cache.mkdir()
        self.binding = cache / "project-board.json"
        self.remote = FakeProject()
        self.board_class = pb.Board
        self.open_board = self.enterContext(patch.object(pb, "Board", side_effect=self.make_board))
        self.enterContext(patch.object(pb, "writer_lock", nullcontext))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def make_board(self, owner, number, title, api, repository, *, drafts=False):
        return self.board_class(owner, number, title, api=self.remote, repository=repository, drafts=drafts)

    def bind(self, **values):
        config = {"owner": "fixture", "number": 7, "expect_title": "Fixture", **values}
        self.binding.write_text(json.dumps(config), encoding="utf-8")

    def test_adopt_numbers_from_github_with_or_without_a_stale_local_queue(self):
        self.bind(repository="fixture/music")
        for stale_queue in (False, True):
            with self.subTest(stale_queue=stale_queue):
                self.remote = FakeProject(project_item(1, "M25", archived=True))
                issue = self.remote.manual_issue(2)
                if stale_queue:
                    (pb.HERE / "QUEUE.md").write_text("Next unused ID is **M99**.\n", encoding="utf-8")
                self.assertEqual(pb.main(["adopt", issue["url"]]), 0)
                self.assertEqual(pb.MARKER.findall(issue["body"]), ["M26"])

    def test_read_only_binding_allows_listing_and_rejects_each_write_before_contact(self):
        self.bind()
        self.assertEqual(pb.main(["list"]), 0)
        self.open_board.reset_mock()
        self.remote.reads.clear()
        for args in [
            ["add", "M01", "wish", "--body", "evidence"], ["seed", "unused.json"],
            ["move", "M01", "Done"], ["note", "M01", "note"],
            ["link-pr", "M01", "https://github.com/fixture/music/pull/1"],
            ["adopt", "https://github.com/fixture/music/issues/1"],
        ]:
            with self.subTest(command=args[0]):
                self.assertEqual(pb.main(args), 1)
                self.open_board.assert_not_called()
                self.assertFalse(self.remote.reads)
                self.assertFalse(self.remote.mutations)

    def test_public_repository_binding_lists_the_board_and_rejects_each_write(self):
        self.remote.repo["isPrivate"] = False
        issue = self.remote.manual_issue(1)
        self.remote.manual_issue(2, key="M02")
        self.bind(repository="fixture/music")
        printed = io.StringIO()
        with redirect_stdout(printed):
            self.assertEqual(pb.main(["list"]), 0)
        listing = json.loads(printed.getvalue())
        self.assertEqual(listing["project"]["write_mode"], "read_only")
        self.assertEqual([row["url"] for row in listing["inbox"]], [issue["url"]])
        seeds = pb.HERE / "seeds.json"
        seeds.write_text(json.dumps([seed_row("M03")]), encoding="utf-8")
        for args in [
            ["add", "M03", "wish", "--body", "evidence"], ["seed", str(seeds)],
            ["move", "M02", "Done"], ["note", "M02", "note"],
            ["link-pr", "M02", "https://github.com/fixture/music/pull/1"], ["adopt", issue["url"]],
            # These would send nothing, so only the refusal in main() stops them.
            ["move", "M02", "Todo"], ["note", "M09", "note"], ["link-pr", "M02", "not-a-url"],
        ]:
            with self.subTest(command=args):
                refusal = io.StringIO()
                with redirect_stderr(refusal):
                    self.assertEqual(pb.main(args), 1)
                self.assertIn(pb.PUBLIC_READ_ONLY, refusal.getvalue())
                self.assertFalse(self.remote.mutations)

    def test_drafts_flag_or_true_local_setting_enables_draft_creation(self):
        for key, settings, flags in [("M01", {}, ["--drafts"]), ("M02", {"drafts": True}, [])]:
            self.bind(**settings)
            self.assertEqual(pb.main(flags + ["add", key, "wish", "--body", "evidence"]), 0)
        self.assertEqual([item["content"]["__typename"] for item in self.remote.items], ["DraftIssue", "DraftIssue"])

    def test_repository_binding_writes_issues_and_leaves_existing_drafts_alone(self):
        self.remote.items.append(project_item(1, "M01"))
        self.bind(repository="fixture/music")
        self.assertEqual(pb.main(["add", "M02", "wish", "--body", "evidence"]), 0)
        self.assertEqual(pb.main(["note", "M02", "Evidence from CI"]), 0)
        self.assertIn("Evidence from CI", self.remote.issues[0]["body"])
        before = copy.deepcopy(self.remote.items)
        count = len(self.remote.mutations)
        for command in [["move", "M01", "Done"], ["note", "M01", "A draft-only edit"]]:
            self.assertEqual(pb.main(command), 1)
        self.assertEqual(len(self.remote.mutations), count)
        self.assertEqual(before, self.remote.items)

    def test_draft_permission_is_boolean_and_cannot_mix_with_a_repository(self):
        for settings, flags in [
            ({"drafts": "false"}, []), ({"drafts": 1}, []), ({"drafts": ["true"]}, []),
            ({"repository": "fixture/music", "drafts": True}, []),
            ({"repository": "fixture/music"}, ["--drafts"]), ({"drafts": True}, ["--repository", "fixture/music"]),
        ]:
            with self.subTest(settings=settings, flags=flags):
                self.bind(**settings)
                self.assertEqual(pb.main(flags + ["add", "M01", "wish", "--body", "evidence"]), 1)
                self.open_board.assert_not_called()

    def test_changing_project_does_not_inherit_draft_or_repository_write_permission(self):
        for settings in [{"drafts": True}, {"repository": "fixture/music"}]:
            with self.subTest(settings=settings):
                self.bind(**settings)
                args = ["--owner", "fork", "--number", "11", "--expect-title", "Fork"]
                self.assertEqual(pb.main(args + ["add", "M01", "wish", "--body", "evidence"]), 1)
                self.open_board.assert_not_called()

    def test_direct_board_without_draft_opt_in_refuses_mutations(self):
        self.remote.items.append(project_item(1, "M01"))
        board = self.board_class("fixture", 7, "Fixture", api=self.remote)
        with self.assertRaises(pb.BoardError):
            board.seed([seed_row("M02")])
        with self.assertRaises(pb.BoardError):
            board.note("M01", "No draft consent")
        with self.assertRaises(pb.BoardError):
            board.move("M01", "Done")
        self.assertFalse(self.remote.mutations)


if __name__ == "__main__":
    unittest.main()
