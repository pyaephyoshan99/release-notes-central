"""GitHub API: pull requests, commits, the prod-deployed tag."""

from __future__ import annotations

from collections.abc import Iterable

import requests

from ..clients.http import TIMEOUT, ApiSession
from ..errors import ReleaseNotesError
from ..models import PullRequest

GITHUB_API = "https://api.github.com"


def _pull_request(data: dict) -> PullRequest:
    return PullRequest(
        number=data["number"],
        title=data.get("title") or "",
        body=data.get("body") or "",
        branch=(data.get("head") or {}).get("ref") or "",
        url=data.get("html_url") or "",
        author=(data.get("user") or {}).get("login") or "",
        merged_at=data.get("merged_at") or "",
        state=data.get("state") or "",
        draft=bool(data.get("draft")),
        merge_sha=data.get("merge_commit_sha") or "",
    )


class GitHub:
    """The few GitHub REST calls the tools need, for one repository."""

    def __init__(self, token: str, repository: str, session: requests.Session | None = None):
        self.repo = repository
        self.s = session or ApiSession("GitHub")
        self.s.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )

    def _url(self, path: str) -> str:
        return f"{GITHUB_API}/repos/{self.repo}{path}"

    @staticmethod
    def _check(r: requests.Response, what: str) -> None:
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = r.text[:200]
            raise ReleaseNotesError(f"GitHub error {r.status_code} on {what}: {msg}")

    def tag_sha(self, tag: str) -> str | None:
        """Return the commit a tag points to, or None when the tag does not exist."""
        r = self.s.get(self._url(f"/git/ref/tags/{tag}"), timeout=TIMEOUT)
        if r.status_code == 404:
            return None
        self._check(r, f"tag {tag}")
        obj = r.json()["object"]
        if obj["type"] == "tag":  # An annotated tag: follow it to its commit.
            r = self.s.get(self._url(f"/git/tags/{obj['sha']}"), timeout=TIMEOUT)
            self._check(r, f"tag {tag}")
            obj = r.json()["object"]
        return obj["sha"]

    def set_tag(self, tag: str, sha: str) -> None:
        """Point a lightweight tag at `sha`, creating it if needed."""
        r = self.s.patch(
            self._url(f"/git/refs/tags/{tag}"), json={"sha": sha, "force": True}, timeout=TIMEOUT
        )
        if r.status_code in (404, 422):
            r = self.s.post(
                self._url("/git/refs"), json={"ref": f"refs/tags/{tag}", "sha": sha},
                timeout=TIMEOUT,
            )
        self._check(r, f"moving tag {tag}")

    def compare(self, base: str, head: str) -> tuple[str, list[str]]:
        """Return the comparison status and the commits in `head` but not in `base`.

        Status is ahead, behind, identical or diverged. Commits are oldest first.
        """
        status, shas, page = "", [], 1
        while True:
            r = self.s.get(
                self._url(f"/compare/{base}...{head}"),
                params={"per_page": 100, "page": page},
                timeout=TIMEOUT,
            )
            self._check(r, f"compare {base[:7]}...{head[:7]}")
            body = r.json()
            status = body["status"]
            commits = body.get("commits", [])
            shas.extend(c["sha"] for c in commits)
            if len(commits) < 100 or len(shas) >= body.get("total_commits", 0):
                return status, shas
            page += 1

    def contains(self, sha: str, head: str) -> bool:
        """Whether commit `sha` is part of `head` (head is the same commit or after it)."""
        r = self.s.get(self._url(f"/compare/{sha}...{head}"), params={"per_page": 1}, timeout=TIMEOUT)
        self._check(r, f"compare {sha[:7]}...{head[:7]}")
        return r.json()["status"] in ("ahead", "identical")

    def merged_pulls_for_commit(self, sha: str) -> list[PullRequest]:
        r = self.s.get(self._url(f"/commits/{sha}/pulls"), timeout=TIMEOUT)
        self._check(r, f"pull requests of {sha[:7]}")
        return [_pull_request(p) for p in r.json() if p.get("merged_at")]

    def pull(self, number: int) -> PullRequest:
        r = self.s.get(self._url(f"/pulls/{number}"), timeout=TIMEOUT)
        self._check(r, f"PR #{number}")
        return _pull_request(r.json())

    def comment_on_pull(self, number: int, text: str) -> None:
        r = self.s.post(self._url(f"/issues/{number}/comments"), json={"body": text}, timeout=TIMEOUT)
        self._check(r, f"commenting on PR #{number}")

    def set_pull_body(self, number: int, body: str) -> None:
        r = self.s.patch(self._url(f"/pulls/{number}"), json={"body": body}, timeout=TIMEOUT)
        self._check(r, f"updating the description of PR #{number}")

    def pull_files(self, number: int) -> list[str]:
        """The paths a pull request changed (the first 100)."""
        r = self.s.get(self._url(f"/pulls/{number}/files"), params={"per_page": 100}, timeout=TIMEOUT)
        self._check(r, f"files of PR #{number}")
        return [f["filename"] for f in r.json()]

    def recent_pulls(self) -> list[PullRequest]:
        """The 100 most recently updated pull requests, open or closed."""
        r = self.s.get(
            self._url("/pulls"),
            params={"state": "all", "sort": "updated", "direction": "desc", "per_page": 100},
            timeout=TIMEOUT,
        )
        self._check(r, "recent pull requests")
        return [_pull_request(p) for p in r.json()]

    def pull_commit_messages(self, number: int) -> list[str]:
        """The commit messages of a pull request (the first 100)."""
        r = self.s.get(self._url(f"/pulls/{number}/commits"), params={"per_page": 100}, timeout=TIMEOUT)
        self._check(r, f"commits of PR #{number}")
        return [(c.get("commit") or {}).get("message", "") for c in r.json()]


def merged_pulls(github: GitHub, shas: Iterable[str]) -> list[PullRequest]:
    """The merged pull requests behind these commits, each once, in merge order."""
    pulls: dict[int, PullRequest] = {}
    for sha in shas:
        for pr in github.merged_pulls_for_commit(sha):
            pulls.setdefault(pr.number, pr)
    return sorted(pulls.values(), key=lambda pr: (pr.merged_at, pr.number))
