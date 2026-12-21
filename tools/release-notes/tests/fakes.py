"""In-memory GitHub, Asana and Slack with the same methods the tools call. No network."""

from __future__ import annotations

from dataclasses import replace

from release_notes import AiMatch, AsanaTask, Candidate, PullRequest, ReleaseNotesError

SPRINTS = "1111111111111111"
SUPPORT = "2222222222222222"
WORKSPACE = "9999999999999999"


def task(gid: str, name: str, *projects: tuple[str, str], tags: tuple[str, ...] = ()) -> AsanaTask:
    return AsanaTask(
        gid=gid,
        name=name,
        url=f"https://app.asana.com/0/0/{gid}",
        tags=tags,
        projects=tuple(projects) or ((SPRINTS, "Sprints"),),
        workspace=WORKSPACE,
    )


def pr(number: int, title: str = "", body: str = "", branch: str = "feature/x",
       merged_at: str = "") -> PullRequest:
    return PullRequest(
        number=number,
        title=title or f"PR {number}",
        body=body,
        branch=branch,
        url=f"https://github.com/acme/app/pull/{number}",
        author="dev",
        merged_at=merged_at or f"2026-12-11T0{number % 10}:00:00Z",
        merge_sha=f"m{number}",
    )


def link(task_gid: str) -> str:
    return f"Asana: https://app.asana.com/0/{SPRINTS}/{task_gid}"


class FakeGitHub:
    def __init__(self, tag: str | None = "old", status: str = "ahead",
                 commits: dict[str, list[PullRequest]] | None = None):
        self.tags: dict[str, str] = {"prod-deployed": tag} if tag else {}
        self.status = status
        self.commits = commits or {}
        self.compared: list[tuple[str, str]] = []
        self.open_pulls: dict[int, PullRequest] = {}  # for --suggest
        self.bodies: list[tuple[int, str]] = []       # descriptions written
        self.pr_comments: list[tuple[int, str]] = []  # comments on PRs
        self.recent: list[PullRequest] = []           # recent_pulls, newest first
        self.in_production: set[str] = set()          # merge commits contained in the deploy
        self.recent_asked = 0

    def contains(self, sha: str, head: str) -> bool:
        return sha in self.in_production

    def recent_pulls(self) -> list[PullRequest]:
        self.recent_asked += 1
        return self.recent

    def pull(self, number: int) -> PullRequest:
        return self.open_pulls[number]

    def comment_on_pull(self, number: int, text: str) -> None:
        self.pr_comments.append((number, text))

    def set_pull_body(self, number: int, body: str) -> None:
        self.bodies.append((number, body))
        self.open_pulls[number] = replace(self.open_pulls[number], body=body)

    def tag_sha(self, tag: str) -> str | None:
        return self.tags.get(tag)

    def set_tag(self, tag: str, sha: str) -> None:
        self.tags[tag] = sha

    def compare(self, base: str, head: str) -> tuple[str, list[str]]:
        self.compared.append((base, head))
        return self.status, list(self.commits)

    def merged_pulls_for_commit(self, sha: str) -> list[PullRequest]:
        return self.commits.get(sha, [])

    def pull_files(self, number: int) -> list[str]:
        return [f"src/feature_{number}.py"]

    def pull_commit_messages(self, number: int) -> list[str]:
        return [f"Commit for PR {number}"]


class FakeAsana:
    def __init__(self, *tasks: AsanaTask, sections: dict[tuple[str, str], str] | None = None):
        self.tasks = {t.gid: t for t in tasks}
        self.sections = sections if sections is not None else {
            (SPRINTS, "released - prd deployed"): "sec-sprints-released",
            (SUPPORT, "released - prd deployed"): "sec-support-released",
        }
        self.moves: list[tuple[str, str]] = []
        self.tagged: list[tuple[str, str]] = []
        self.fail_tagging = False
        # section gid -> task gids in it, in order; moves and tags keep it up to date.
        self.in_section: dict[str, list[str]] = {}
        # task gid -> the section name it is in now, for open_tasks (AI candidates).
        self.section_of: dict[str, str] = {}
        self.comments: list[tuple[str, str]] = []
        self.untagged: list[tuple[str, str]] = []
        self.fail_comments = False

    def task(self, gid: str) -> AsanaTask | None:
        return self.tasks.get(gid)

    def section(self, project_gid: str, name: str) -> str | None:
        return self.sections.get((project_gid, name.strip().lower()))

    def move_to_section(self, task_gid: str, section_gid: str) -> None:
        self.moves.append((task_gid, section_gid))
        for gids in self.in_section.values():
            if task_gid in gids:
                gids.remove(task_gid)
        self.in_section.setdefault(section_gid, []).append(task_gid)

    def open_tasks(self, project_gid: str, completed_since: str) -> list[Candidate]:
        return [
            Candidate(t, self.section_of.get(t.gid, "In progress"), f"Notes of {t.name}")
            for t in self.tasks.values()
            if any(gid == project_gid for gid, _ in t.projects)
        ]

    def comment(self, task_gid: str, text: str) -> None:
        if self.fail_comments:
            raise ReleaseNotesError("Asana error 500 on commenting")
        self.comments.append((task_gid, text))

    def task_comments(self, task_gid: str) -> list[str]:
        return [text for gid, text in self.comments if gid == task_gid]

    def section_tasks(self, section_gid: str) -> list[AsanaTask]:
        return [self.tasks[gid] for gid in self.in_section.get(section_gid, [])]

    def remove_tag(self, task_gid: str, tag_gid: str) -> None:
        self.untagged.append((task_gid, tag_gid))
        t = self.tasks[task_gid]
        self.tasks[task_gid] = replace(t, tags=tuple(n for n in t.tags if n != tag_gid.removeprefix("tag-")))

    def tag_gid(self, workspace_gid: str, name: str) -> str:
        return f"tag-{name}"

    def add_tag(self, task_gid: str, tag_gid: str) -> None:
        if self.fail_tagging:
            raise ReleaseNotesError("Asana error 500 on tagging")
        self.tagged.append((task_gid, tag_gid))
        t = self.tasks[task_gid]
        self.tasks[task_gid] = replace(t, tags=t.tags + (tag_gid.removeprefix("tag-"),))

    @property
    def changed(self) -> bool:
        return bool(self.moves or self.tagged)


class FakeSlack:
    def __init__(self, fail: str | None = None, fail_after: int | None = None, warning: str = ""):
        self.fail = fail
        self.fail_after = fail_after  # fail every release-notes post after this many
        self.warning = warning
        self.posts: list[tuple[str, str]] = []

    def post(self, channel: str, text: str) -> str:
        notes_posted = sum(1 for _, t in self.posts if not t.startswith(":warning:"))
        if not text.startswith(":warning:") and (
            self.fail or (self.fail_after is not None and notes_posted >= self.fail_after)
        ):
            raise ReleaseNotesError(f"Slack error: {self.fail or 'rate_limited'}")
        self.posts.append((channel, text))
        return self.warning


class FakeMatcher:
    """Answers with fixed matches and records what it was asked. `then` answers the second
    and later calls (asking again with earlier pull requests shown); `fail_then` fails them."""

    def __init__(self, *matches: AiMatch, fail: str | None = None,
                 then: tuple[AiMatch, ...] | None = None, fail_then: str | None = None,
                 parts_answer: dict[int, str] | None = None, fail_parts: str | None = None):
        self.matches = list(matches)
        self.fail = fail
        self.then = then
        self.fail_then = fail_then
        self.calls: list[tuple[list, list]] = []
        self.parts_answer = parts_answer or {}
        self.fail_parts = fail_parts
        self.parts_calls: list[list[int]] = []  # PR numbers asked "which part?"

    def parts(self, prs):
        self.parts_calls.append([clue.pr.number for clue in prs])
        if self.fail_parts:
            raise ReleaseNotesError(self.fail_parts)
        return {clue.pr.number: self.parts_answer.get(clue.pr.number, "Other") for clue in prs}

    def match(self, prs, candidates):
        self.calls.append((prs, candidates))
        if self.fail:
            raise ReleaseNotesError(self.fail)
        if len(self.calls) > 1:
            if self.fail_then:
                raise ReleaseNotesError(self.fail_then)
            if self.then is not None:
                return list(self.then)
        return self.matches
