"""Read a private GitHub user Project. Bind a private repository or opt into drafts to write music tasks.

A public repository is only read: `list` works, every write is refused.
"""

import argparse
from contextlib import closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from functools import partial
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys


HERE = Path(__file__).resolve().parent
APP_NAME = "ADHD Player"
LEGACY_NAMES = ("Music That Works",)
PREFIX = f"{APP_NAME} · "
KEY = r"M(?:0[1-9]|[1-9][0-9]+)"
_PREFIXES = "|".join(re.escape(f"{name} · ") for name in (APP_NAME, *LEGACY_NAMES))
TITLE_KEY = re.compile(rf"(?:{_PREFIXES})({KEY}) · ")
MARKER = re.compile(rf"^<!-- music-that-works:({KEY}) -->\r?$", re.MULTILINE)
PENDING = " [initial status pending]"
ACTIVE = "In Progress"
AGENT_NAME = re.compile(r"[a-z][a-z0-9-]*/[1-9][0-9]*")

ITEM_FIELDS = """
    id fullDatabaseId isArchived
    status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
    agent: fieldValueByName(name: "Agent") { ... on ProjectV2ItemFieldTextValue { text } }
    repoField: fieldValueByName(name: "Repository") {
        ... on ProjectV2ItemFieldRepositoryValue { repository { nameWithOwner } }
    }
    content {
        __typename
        ... on DraftIssue { id title body }
        ... on Issue { id title body url repository { nameWithOwner } }
        ... on PullRequest { title }
    }
"""
PAGE = """
query MusicBoard($owner: String!, $number: Int!, $after: String) {
    user(login: $owner) {
        login
        projectV2(number: $number) {
            id number title url public closed
            status: field(name: "Status") { ... on ProjectV2SingleSelectField { id options { id name } } }
            agentField: field(name: "Agent") { ... on ProjectV2Field { id } }
            items(first: 100, after: $after, archivedStates: [ARCHIVED, NOT_ARCHIVED]) {
                pageInfo { hasNextPage endCursor }
                nodes { """ + ITEM_FIELDS + """ }
            }
        }
    }
}"""
READ_ITEM = """
query MusicInboxItem($id: ID!) {
    node(id: $id) {
        ... on ProjectV2Item { project { id public closed } """ + ITEM_FIELDS + """ }
    }
}"""
CREATE = """
mutation MusicCreate($input: AddProjectV2DraftIssueInput!) {
    addProjectV2DraftIssue(input: $input) { projectItem { """ + ITEM_FIELDS + """ } }
}"""
SET_STATUS = """
mutation MusicStatus($input: UpdateProjectV2ItemFieldValueInput!) {
    updateProjectV2ItemFieldValue(input: $input) {
        projectV2Item { id status: fieldValueByName(name: "Status") {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
        } }
    }
}"""
SET_AGENT = """
mutation MusicAgent($input: UpdateProjectV2ItemFieldValueInput!) {
    updateProjectV2ItemFieldValue(input: $input) {
        projectV2Item { id agent: fieldValueByName(name: "Agent") {
            ... on ProjectV2ItemFieldTextValue { text }
        } }
    }
}"""
CLEAR_AGENT = """
mutation MusicClearAgent($input: ClearProjectV2ItemFieldValueInput!) {
    clearProjectV2ItemFieldValue(input: $input) {
        projectV2Item { id agent: fieldValueByName(name: "Agent") {
            ... on ProjectV2ItemFieldTextValue { text }
        } }
    }
}"""
EDIT = """
mutation MusicEdit($input: UpdateProjectV2DraftIssueInput!) {
    updateProjectV2DraftIssue(input: $input) { draftIssue { id title body } }
}"""


class BoardError(ValueError):
    pass


READ_ONLY = (
    "This project binding is read-only. Set repository to OWNER/NAME for native issue cards, "
    "or explicitly select drafts: true (or --drafts) for a draft-only project."
)
PUBLIC_READ_ONLY = (
    "The bound repository is public, so this helper only reads its board. "
    "Open and edit the issues on GitHub itself; the project's own workflows move the cards."
)


def reading_only(api):
    """Pass queries through and refuse every mutation."""
    def guarded(query, **variables):
        if query.lstrip().startswith("mutation"):
            raise BoardError(PUBLIC_READ_ONLY)
        return api(query, **variables)
    return guarded


def validate_write_mode(repository, drafts):
    if type(drafts) is not bool:
        raise BoardError("The drafts binding must be a JSON boolean.")
    if repository and drafts:
        raise BoardError("Choose either a repository or draft-only mode for this project.")


def record_keys(owners, content_id, title_key, markers):
    for key in set(markers) | ({title_key[1]} if title_key else set()):
        owners.setdefault(key, set()).add(content_id)


def graphql(query, *, gh_bin=None, gh_config_dir=None, **variables):
    binary = os.environ.get("GH_BIN") or gh_bin or shutil.which("gh")
    if not binary:
        binary = HERE.parents[1] / "tools/github-cli/2.105.0/gh.exe"
        if not binary.is_file():
            raise BoardError("Install gh or set GH_BIN to its executable.")
    env = os.environ.copy()
    if gh_config_dir:
        env.setdefault("GH_CONFIG_DIR", gh_config_dir)
    proc = subprocess.run(
        [str(binary), "api", "--hostname", "github.com", "graphql", "--input", "-"],
        input=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        capture_output=True, timeout=90, env=env,
    )
    if proc.returncode:
        raise BoardError(proc.stderr.decode("utf-8", "replace").strip() or "gh api failed")
    response = json.loads(proc.stdout)
    if response.get("errors"):
        raise BoardError(" / ".join(error["message"] for error in response["errors"]))
    return response["data"]


ISSUE_FIELDS = "__typename id title body url repository { nameWithOwner }"
REPO_PAGE = """
query MusicRepository($owner: String!, $name: String!, $after: String) {
    repository(owner: $owner, name: $name) {
        id nameWithOwner isPrivate isArchived hasIssuesEnabled
        issues(first: 100, after: $after, states: [OPEN, CLOSED]) {
            pageInfo { hasNextPage endCursor }
            nodes { """ + ISSUE_FIELDS + """ }
        }
    }
}"""
CREATE_ISSUE = """
mutation MusicCreateIssue($input: CreateIssueInput!) {
    createIssue(input: $input) { issue { """ + ISSUE_FIELDS + """ } }
}"""
ATTACH_ISSUE = """
mutation MusicAttachIssue($input: AddProjectV2ItemByIdInput!) {
    addProjectV2ItemById(input: $input) { item { """ + ITEM_FIELDS + """ } }
}"""
EDIT_ISSUE = """
mutation MusicEditIssue($input: UpdateIssueInput!) {
    updateIssue(input: $input) { issue { """ + ISSUE_FIELDS + """ } }
}"""


class RepositoryIssues:
    """Own only issues with our marker in the explicitly selected repository."""

    def __init__(self, api, full_name):
        if not isinstance(full_name, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", full_name, re.ASCII):
            raise BoardError("Use OWNER/NAME for the GitHub repository.")
        self.api, self.full_name = api, full_name
        self.issues = {}
        self.collisions = set()
        self.key_owners = {}
        owner, name = full_name.split("/")
        after = None
        seen = set()
        self.repo_id = None
        self.public = False
        while True:
            repo = api(REPO_PAGE, owner=owner, name=name, after=after)["repository"]
            if (not repo or repo["nameWithOwner"].casefold() != full_name.casefold()
                    or type(repo["isPrivate"]) is not bool or repo["isArchived"]
                    or not repo["hasIssuesEnabled"] or self.repo_id not in (None, repo["id"])):
                raise BoardError("Expected the configured unarchived repository with Issues enabled.")
            self.repo_id = repo["id"]
            self.public = self.public or not repo["isPrivate"]
            for issue in repo["issues"]["nodes"]:
                self.index(issue)
            page = repo["issues"]["pageInfo"]
            if not page["hasNextPage"]:
                break
            after = page["endCursor"]
            if not after or after in seen:
                raise BoardError("GitHub returned an incomplete repository issue page.")
            seen.add(after)
        # A public repository is only read: whatever is written there is public, and anyone
        # can open an issue there that carries a card's marker or title.
        if self.public:
            self.api = reading_only(api)

    def check_scope(self, issue):
        if (not issue or issue.get("__typename") != "Issue"
                or issue.get("repository", {}).get("nameWithOwner", "").casefold() != self.full_name.casefold()):
            raise BoardError("GitHub returned an issue outside the selected repository.")

    def index(self, issue):
        self.check_scope(issue)
        keys = MARKER.findall(issue["body"] or "")
        title_key = TITLE_KEY.match(issue["title"])
        record_keys(self.key_owners, issue["id"], title_key, keys)
        if len(keys) != 1 or (title_key and title_key[1] != keys[0]):
            self.collisions.update(keys)
            if title_key:
                self.collisions.add(title_key[1])
            return
        key, = keys
        if key in self.issues and self.issues[key]["id"] != issue["id"]:
            self.collisions.add(key)
        self.issues[key] = issue

    def lookup(self, key):
        if key in self.collisions:
            raise BoardError(f"{key} has a conflicting title or ownership marker in {self.full_name}.")
        return self.issues.get(key)

    def attach(self, project_id, key, title, body):
        issue = self.lookup(key)
        if not issue:
            if MARKER.findall(body) != [key]:
                raise BoardError(f"Missing the unique ownership marker for {key}.")
            issue = self.api(CREATE_ISSUE, input=dict(
                repositoryId=self.repo_id, title=title, body=body,
            ))["createIssue"]["issue"]
            self.index(issue)
            if self.lookup(key) != issue:
                raise BoardError(f"GitHub did not confirm creation of {key}. Read the board again.")
        item = self.api(ATTACH_ISSUE, input=dict(
            projectId=project_id, contentId=issue["id"],
        ))["addProjectV2ItemById"]["item"]
        content = item and item.get("content")
        self.check_scope(content)
        if content["id"] != issue["id"] or MARKER.findall(content["body"]) != [key]:
            raise BoardError(f"GitHub did not confirm attaching {key}. Read the board again.")
        return item

    def edit(self, card, **fields):
        issue = self.lookup(card.key)
        if not issue or issue["id"] != card.content_id:
            raise BoardError(f"Missing the matching repository issue for {card.key}.")
        if not fields or fields.keys() - {"title", "body"}:
            raise BoardError("Supported issue edits are title and body.")
        if "body" in fields and MARKER.findall(fields["body"]) != [card.key]:
            raise BoardError(f"The update must preserve the ownership marker for {card.key}.")
        if any(issue[field] != getattr(card, field) for field in fields):
            raise BoardError(f"{card.key} changed since the board read. Read it again before editing.")
        updated = self.api(EDIT_ISSUE, input=dict(id=issue["id"], **fields))["updateIssue"]["issue"]
        self.check_scope(updated)
        if updated["id"] != issue["id"] or any(updated[field] != value for field, value in fields.items()):
            raise BoardError(f"GitHub did not confirm editing {card.key}. Read the board again.")
        self.index(updated)
        return updated


@contextmanager
def writer_lock():
    # All CLI writers in this checkout share an OS-backed lock, released on exit or crash.
    directory = HERE / "cache"
    directory.mkdir(exist_ok=True)
    with closing(sqlite3.connect(directory / "project-board-lock.sqlite", timeout=5)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


@dataclass
class Card:
    key: str | None
    title: str
    body: str
    status: str | None
    archived: bool
    url: str
    item_id: str
    content_id: str
    repository: str | None
    project_repository: str | None
    agent: str | None = None


def no_marker(text):
    if "<!-- music-that-works:" in text:
        raise BoardError("The card ownership marker is reserved.")


class Board:
    """Read the selected project. Draft mutations require a draft-only binding."""

    def __init__(self, owner, number, expected_title, api=graphql, repository=None, *, drafts=False):
        validate_write_mode(repository, drafts)
        self.api = api
        self.owner, self.number, self.expected_title = owner, number, expected_title
        self.repository = repository
        self.drafts = drafts
        self.cards = {}
        self.inbox = {}
        self.collisions = set()
        self.key_owners = {}
        after = None
        seen = set()
        while True:
            user = api(PAGE, owner=owner, number=number, after=after)["user"]
            project = user and user["projectV2"]
            if (not project or user["login"].casefold() != owner.casefold()
                    or project["number"] != number or project["title"] != expected_title
                    or project["public"] is not False or project["closed"]):
                raise BoardError("Expected an open, private user project matching owner, number and title.")
            status = project["status"]
            if not status or not status.get("options"):
                raise BoardError("The project needs a native single-select Status field.")
            self.project_id, self.url = project["id"], project["url"]
            self.field_id = status["id"]
            self.options = {option["name"]: option["id"] for option in status["options"]}
            agent_field = project.get("agentField")
            if not agent_field or not agent_field.get("id"):
                raise BoardError("The project needs an Agent text field.")
            self.agent_field_id = agent_field["id"]
            connection = project["items"]
            for item in connection["nodes"]:
                self.index(item)
            info = connection["pageInfo"]
            if not info["hasNextPage"]:
                break
            after = info["endCursor"]
            if not after or after in seen:
                raise BoardError("GitHub returned an incomplete project page.")
            seen.add(after)
        self.issues = RepositoryIssues(api, repository) if repository else None
        # The board of a public repository is only read as well: its cards are that repository's issues.
        self.read_only = bool(self.issues and self.issues.public)
        if self.read_only:
            self.api = reading_only(api)

    def index(self, item):
        content = item.get("content") or {}
        kind = content.get("__typename")
        repo = (content.get("repository") or {}).get("nameWithOwner")
        if kind == "Issue" and (not self.repository or not repo or repo.casefold() != self.repository.casefold()):
            return
        title = content.get("title", "")
        prefix = TITLE_KEY.match(title)
        body = content.get("body") or ""
        keys = MARKER.findall(body)
        record_keys(self.key_owners, content.get("id") or item["id"], prefix, keys)
        in_inbox = kind == "Issue" and not item["isArchived"] and "<!-- music-that-works:" not in body
        if (kind not in {"DraftIssue", "Issue"} or len(keys) != 1
                or (prefix and prefix[1] != keys[0])):
            self.collisions.update(keys)
            if prefix:
                self.collisions.add(prefix[1])
            if not in_inbox:
                return
        key = keys[0] if keys else None
        card = Card(
            key, title, body, (item.get("status") or {}).get("name"), item["isArchived"],
            content.get("url") or f"{self.url}?pane=issue&itemId={item['fullDatabaseId']}",
            item["id"], content["id"], repo,
            ((item.get("repoField") or {}).get("repository") or {}).get("nameWithOwner"),
            ((item.get("agent") or {}).get("text") or "").strip() or None,
        )
        if in_inbox:
            self.inbox[card.url] = card
        else:
            if key in self.cards and self.cards[key].item_id != item["id"]:
                self.collisions.add(key)
            self.cards[key] = card

    def adopt(self, url):
        """Claim one native issue explicitly placed on this project by a human."""
        url = url.rstrip("/")
        for owned in self.cards.values():
            if owned.repository and owned.url == url:
                return self.lookup(owned.key)
        candidate = self.inbox.get(url)
        if not self.issues or not candidate:
            raise BoardError("Select an issue URL from this board's inbox.")
        item = self.api(READ_ITEM, id=candidate.item_id)["node"]
        project = (item or {}).get("project") or {}
        if (project.get("id") != self.project_id or project.get("public") is not False
                or project.get("closed") is not False or item.get("isArchived") is not False):
            raise BoardError("The inbox item is no longer on the selected open, private project.")
        issue = item.get("content")
        self.issues.check_scope(issue)
        if (issue["id"] != candidate.content_id or issue["url"] != url
                or "<!-- music-that-works:" in issue["body"]):
            raise BoardError("The inbox issue's ownership changed. Read the board again.")
        title, body = issue["title"], issue["body"]
        prefix = TITLE_KEY.match(title)
        if prefix:
            key = prefix[1]
            owners = self.key_owners.get(key, set()) | self.issues.key_owners.get(key, set())
            if owners - {candidate.content_id}:
                raise BoardError(f"{key} appears on another card. Resolve the issue title before adoption.")
        else:
            reserved = self.key_owners.keys() | self.issues.key_owners.keys()
            highest = max((int(key[1:]) for key in reserved), default=0)
            key = f"M{highest + 1:02d}"
            clean_title = title
            for name in (APP_NAME, *LEGACY_NAMES):
                clean_title = clean_title.removeprefix(f"{name} · ")
            title = f"{PREFIX}{key} · {clean_title}"
        if (item.get("status") or {}).get("name") == ACTIVE:
            agent = ((item.get("agent") or {}).get("text") or "").strip()
            self.validate_agent(agent)
            self.check_wip({key: agent})
        fields = {"body": f"<!-- music-that-works:{key} -->\n\n{body}"}
        if title != issue["title"]:
            fields["title"] = title
        updated = self.api(EDIT_ISSUE, input=dict(id=candidate.content_id, **fields))["updateIssue"]["issue"]
        self.issues.check_scope(updated)
        if (updated["id"] != candidate.content_id or updated["url"] != url
                or updated["title"] != title or updated["body"] != fields["body"]):
            raise BoardError("GitHub did not confirm adoption. Read the board again.")
        self.inbox.pop(url)
        self.collisions.discard(key)
        self.issues.collisions.discard(key)
        self.issues.index(updated)
        self.index(dict(item, content=updated))
        return self.lookup(key)

    def lookup(self, key, *, required=True):
        if not isinstance(key, str) or not re.fullmatch(KEY, key):
            raise BoardError(f"Invalid music key: {key!r}. Use M01, M02, …")
        if key in self.collisions:
            raise BoardError(f"{key} has a conflicting title or ownership marker. Inspect the project.")
        card = self.cards.get(key)
        if required and (card is None or card.archived):
            raise BoardError(f"No active, managed music card for {key}.")
        if self.issues:
            issue = self.issues.lookup(key)
            if card and issue and card.content_id != issue["id"]:
                raise BoardError(f"{key} belongs to different content in the project and repository.")
            if card and card.repository and not issue:
                raise BoardError(f"The repository no longer confirms ownership of {key}. Read the project again.")
        return card

    def validate_status(self, status):
        if status not in self.options:
            raise BoardError(f"Unknown Status {status!r}. Options: {', '.join(self.options)}")

    def require_drafts(self):
        if not self.drafts:
            if self.repository:
                raise BoardError("This card is a project draft. The current binding writes repository issues.")
            raise BoardError(READ_ONLY)

    def validate_agent(self, agent):
        if type(agent) is not str or not AGENT_NAME.fullmatch(agent):
            raise BoardError(f"Set Agent to name/N, for example cursor/1. Got {agent!r}.")

    def check_wip(self, updates):
        active = {
            card.key: card.agent or ""
            for card in self.cards.values()
            if card.status == ACTIVE and not card.archived and card.key
        }
        active.update(updates)
        grouped = {}
        for key, agent in active.items():
            grouped.setdefault(agent, []).append(key)
        crowded = [(agent, sorted(keys)) for agent, keys in sorted(grouped.items()) if len(keys) > 1]
        if crowded:
            detail = "; ".join(f"{agent or 'no agent'}: {', '.join(keys)}" for agent, keys in crowded)
            raise BoardError("Each agent can have only one card In Progress. " + detail)

    def write_agent(self, card, agent):
        if card.agent == agent:
            return
        result = self.api(SET_AGENT, input=dict(
            projectId=self.project_id, itemId=card.item_id, fieldId=self.agent_field_id,
            value={"text": agent},
        ))["updateProjectV2ItemFieldValue"]["projectV2Item"]
        text = ((result or {}).get("agent") or {}).get("text")
        if not result or result["id"] != card.item_id or text != agent:
            raise BoardError(f"GitHub did not confirm {card.key} agent {agent!r}. Read the board again.")
        card.agent = agent

    def clear_agent(self, card):
        if not card.agent:
            return
        result = self.api(CLEAR_AGENT, input=dict(
            projectId=self.project_id, itemId=card.item_id, fieldId=self.agent_field_id,
        ))["clearProjectV2ItemFieldValue"]["projectV2Item"]
        text = ((result or {}).get("agent") or {}).get("text")
        if not result or result["id"] != card.item_id or text:
            raise BoardError(f"GitHub did not clear the agent on {card.key}. Read the board again.")
        card.agent = None

    def move(self, key, status, agent=None):
        card = self.lookup(key)
        self.validate_status(status)
        if status == ACTIVE:
            self.validate_agent(agent)
            if card.status == ACTIVE and card.agent and card.agent != agent:
                raise BoardError(f"{key} is in progress with {card.agent}.")
            self.check_wip({key: agent})
        elif agent:
            raise BoardError("Set Agent only while moving a card to In Progress.")
        if card.status != status:
            if not card.repository:
                self.require_drafts()
            result = self.api(SET_STATUS, input=dict(
                projectId=self.project_id, itemId=card.item_id, fieldId=self.field_id,
                value={"singleSelectOptionId": self.options[status]},
            ))["updateProjectV2ItemFieldValue"]["projectV2Item"]
            if not result or result["id"] != card.item_id or (result["status"] or {}).get("name") != status:
                raise BoardError(f"GitHub did not confirm {key} in {status!r}. Read the board again.")
            card.status = status
        if status == ACTIVE:
            self.write_agent(card, agent)
        else:
            self.clear_agent(card)
        return card

    def edit(self, card, **fields):
        if card.repository:
            updated = self.issues.edit(card, **fields)
        else:
            self.require_drafts()
            draft = self.api(EDIT, input=dict(draftIssueId=card.content_id, **fields))
            updated = draft["updateProjectV2DraftIssue"]["draftIssue"]
        if not updated or updated["id"] != card.content_id or any(updated[k] != v for k, v in fields.items()):
            raise BoardError(f"GitHub did not confirm the edit to {card.key}. Read the board again.")
        card.body, card.title = updated["body"], updated["title"]

    def note(self, key, message):
        card = self.lookup(key)
        message = message.strip()
        if not message:
            raise BoardError("Provide a note to append.")
        no_marker(message)
        paragraph = "\n\n" + message
        if paragraph + "\n\n" not in (card.body.replace("\r\n", "\n").rstrip() + "\n\n"):
            self.edit(card, body=card.body + paragraph)
        return card

    def seed(self, rows):
        if not isinstance(rows, list):
            raise BoardError("The seed manifest must be a JSON array.")
        seen = set()
        new_active = {}
        for row in rows:
            if not isinstance(row, dict) or not {"key", "title", "body", "status"} <= set(row) <= {"key", "title", "body", "status", "agent"}:
                raise BoardError("Each entry needs key, title, body and status.")
            if not all(isinstance(value, str) for value in row.values()):
                raise BoardError("All manifest values must be strings.")
            key, title = row["key"], row["title"]
            card = self.lookup(key, required=False)
            if card is None and not self.repository:
                self.require_drafts()
            if card and not card.repository and not card.archived and card.title == f"{PREFIX}{key} · {title.strip()}{PENDING}":
                self.require_drafts()
            if key in seen or not title.strip() or len(title.splitlines()) != 1 or title.endswith(PENDING):
                raise BoardError(f"Duplicate key or invalid short title: {key}")
            seen.add(key)
            no_marker(row["body"])
            self.validate_status(row["status"])
            unfinished = card and not card.archived and card.title.endswith(PENDING) and not card.status
            claiming = row["status"] == ACTIVE and (not card or unfinished or (card.status == ACTIVE and not card.agent))
            if claiming:
                self.validate_agent(row.get("agent"))
                new_active[key] = row["agent"]
        if new_active:
            self.check_wip(new_active)
        for row in rows:
            self.seed_one(**row)
        return [self.cards[row["key"]] for row in rows]

    def seed_one(self, key, title, body, status, agent=None):
        # GitHub assigns the native field in a separate mutation. Only unfinished
        # creations carry this suffix. A completed draft is never rewritten by seed.
        final_title = f"{PREFIX}{key} · {title.strip()}"
        card = self.cards.get(key)
        new_item = card is None
        if new_item:
            marked_body = f"<!-- music-that-works:{key} -->\n\n{body}"
            if self.issues:
                created = self.issues.attach(self.project_id, key, final_title + PENDING, marked_body)
            else:
                self.require_drafts()
                result = self.api(CREATE, input=dict(
                    projectId=self.project_id, title=final_title + PENDING, body=marked_body,
                ))
                created = result["addProjectV2DraftIssue"]["projectItem"]
            if not created:
                raise BoardError(f"GitHub did not confirm creating {key}. Rerun the same seed.")
            self.index(created)
            card = self.lookup(key)
        if card.archived:
            return
        pending_title = card.title == final_title + PENDING
        if new_item or (pending_title and card.status is None):
            self.move(key, status, agent=agent)
        elif card.status == ACTIVE and agent and card.agent != agent:
            if card.agent:
                raise BoardError(f"{key} is in progress with {card.agent}.")
            self.write_agent(card, agent)
        elif pending_title and card.status != status:
            print(f"{key}: retained existing Status {card.status!r} while resuming the import.", file=sys.stderr)
        if pending_title:
            self.edit(card, title=final_title)

    def listing(self):
        mode = "issues" if self.repository and not self.read_only else "drafts" if self.drafts else "read_only"
        return dict(
            project=dict(owner=self.owner, number=self.number, title=self.expected_title, url=self.url,
                         repository=self.repository, write_mode=mode),
            statuses=list(self.options), cards=[asdict(c) for c in sorted(self.cards.values(), key=lambda c: int(c.key[1:]))],
            inbox=[asdict(card) for card in self.inbox.values()],
            conflicts=sorted(self.collisions),
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", help="GitHub user owning the private project")
    parser.add_argument("--number", type=int, help="number of that user's project")
    parser.add_argument("--expect-title", help="exact project title")
    parser.add_argument("--repository", help="owner/name of a private repository for native issue cards; "
                                             "a public one is only read")
    parser.add_argument("--drafts", action="store_true", help="explicitly enable draft-only writes for this project")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list managed music cards and native statuses")
    commands.add_parser("adopt", help="give one human-created inbox issue a free music ID").add_argument("url")
    commands.add_parser("seed", help="import missing cards from a JSON array").add_argument("path", type=Path)
    add = commands.add_parser("add", help="capture one wish, preserving an existing card with this key")
    add.add_argument("key")
    add.add_argument("title")
    add.add_argument("--body", required=True)
    add.add_argument("--status", default="Todo")
    add.add_argument("--agent", help="name/N required when status is In Progress")
    move = commands.add_parser("move", help="set the native project Status")
    move.add_argument("key")
    move.add_argument("status")
    move.add_argument("--agent", help="name/N required for In Progress; cleared for other statuses")
    for command, field, help_text in [
        ("note", "text", "append a checkpoint, blocker, or verification"),
        ("link-pr", "url", "add a pull request URL to the card"),
    ]:
        action = commands.add_parser(command, help=help_text)
        action.add_argument("key")
        action.add_argument(field)
    args = parser.parse_args(argv)
    try:
        config_path = HERE / "cache/project-board.json"
        config = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
        if not isinstance(config, dict):
            raise BoardError("The local project binding must be a JSON object.")
        owner = args.owner or config.get("owner")
        number = args.number if args.number is not None else config.get("number")
        title = args.expect_title or config.get("expect_title")
        if not owner or type(number) is not int or number < 1 or not title:
            raise BoardError("Set --owner, --number and --expect-title, or configure cache/project-board.json.")
        # A new destination must choose its own write mode.
        same_binding = (owner, number, title) == (config.get("owner"), config.get("number"), config.get("expect_title"))
        repository = args.repository or (config.get("repository") if same_binding else None)
        bound_drafts = config.get("drafts", False) if same_binding else False
        validate_write_mode(repository, bound_drafts)
        drafts = args.drafts or bound_drafts
        validate_write_mode(repository, drafts)
        if args.command != "list" and not (repository or drafts):
            raise BoardError(READ_ONLY)
        if args.command == "adopt" and not repository:
            raise BoardError("Adoption requires a repository binding for native issue cards.")
        api = partial(graphql, gh_bin=config.get("gh_bin"), gh_config_dir=config.get("gh_config_dir"))
        with nullcontext() if args.command == "list" else writer_lock():
            board = Board(owner, number, title, api, repository, drafts=drafts)
            if args.command != "list" and board.read_only is True:
                raise BoardError(PUBLIC_READ_ONLY)
            if args.command == "list":
                result = board.listing()
            elif args.command == "adopt":
                result = asdict(board.adopt(args.url))
            elif args.command == "seed":
                cards = board.seed(json.loads(args.path.read_text(encoding="utf-8-sig")))
                result = [asdict(card) for card in cards]
            elif args.command == "add":
                row = dict(key=args.key, title=args.title, body=args.body, status=args.status)
                if args.agent:
                    row["agent"] = args.agent
                card, = board.seed([row])
                result = asdict(card)
            elif args.command == "move":
                result = asdict(board.move(args.key, args.status, agent=args.agent))
            elif args.command == "note":
                result = asdict(board.note(args.key, args.text))
            else:
                if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/pull/[1-9][0-9]*/?", args.url, re.ASCII):
                    raise BoardError("Use a GitHub pull request URL ending in /pull/NUMBER.")
                result = asdict(board.note(args.key, "Pull request: " + args.url.rstrip("/")))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"project_board: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
