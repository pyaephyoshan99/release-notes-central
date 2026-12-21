"""The data the bot passes around: pull requests, Asana tasks, AI matches."""

from __future__ import annotations

from dataclasses import dataclass

from .links import (
    NO_TASK_TICKED,
    PART_TICKED,
    asana_task_ids,
    part_label,
    partial_task_ids,
    says_no_task,
    ticked,
)


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    body: str
    branch: str
    url: str
    author: str
    merged_at: str
    state: str = ""
    draft: bool = False
    merge_sha: str = ""

    @property
    def asana_task_ids(self) -> list[str]:
        return asana_task_ids(self.title, self.body, branch=self.branch)

    @property
    def partial_task_ids(self) -> set[str]:
        """Linked tasks this pull request does only part of: "(part)" after a link, or the
        "Only part of this task" box ticked (then all its tasks)."""
        if ticked(PART_TICKED, self.body):
            return set(self.asana_task_ids)
        return partial_task_ids(self.title, self.body)

    @property
    def part_label(self) -> str:
        """The part of the product it changes, as written in its description: "Frontend"..."""
        return part_label(self.body, self.title)

    @property
    def no_task(self) -> bool:
        """This pull request has no task, on purpose: the "no Asana task" box is ticked, or it
        has no link and says "Asana: none"."""
        if ticked(NO_TASK_TICKED, self.body):
            return True
        return not self.asana_task_ids and says_no_task(self.title, self.body)


@dataclass(frozen=True)
class AsanaTask:
    gid: str
    name: str
    url: str
    tags: tuple[str, ...]
    # (project gid, project name), in Asana's order.
    projects: tuple[tuple[str, str], ...]
    workspace: str


Groups = list[tuple[str, list[AsanaTask]]]


@dataclass(frozen=True)
class PartlyLive:
    """A task with only some of its pull requests in production: (label, text, url) of each,
    the label naming the part ("Frontend") or empty."""

    task: AsanaTask
    parts: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Candidate:
    """An Asana task a pull request might implement."""

    task: AsanaTask
    section: str
    notes: str
    # Other pull requests already linked to the task, described in a line each. Only filled
    # in when asking again whether a pull request finishes a task (see recheck_partial).
    earlier_work: tuple[str, ...] = ()


@dataclass(frozen=True)
class PrClues:
    """What the AI reads about one pull request."""

    pr: PullRequest
    files: list[str]
    commits: list[str]
    repository: str = ""


@dataclass(frozen=True)
class AiMatch:
    pr_number: int
    task_ids: tuple[str, ...]
    confidence: str
    reason: str
    # The AI thinks the PR does only part of the task's work (e.g. the frontend of a task that
    # also needs a backend change), so the task should not be marked released yet.
    partial: bool = False
    # Which part of the product the PR changes: one of PART_LABELS.
    part: str = ""
