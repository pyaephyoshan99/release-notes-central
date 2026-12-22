"""Grouping tasks by project and writing the Slack message (split when long)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from .clients.slack import Slack
from .config import Log
from .errors import ReleaseNotesError
from .models import AsanaTask, Groups, PartlyLive, PullRequest


def slack_escape(text: str) -> str:
    """Escape the three characters Slack treats as markup in message text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_link(url: str, text: str) -> str:
    return f"<{url}|{slack_escape(text)}>"


def _part_text(label: str, link: str) -> str:
    return f"*{slack_escape(label)}* ({link})" if label else link


def home_project(task: AsanaTask, projects: list[tuple[str, str]]) -> str | None:
    """The project a task is listed under: the first configured project it is in, else
    its own first project, else None."""
    for _, gid in projects:
        if any(gid == p for p, _ in task.projects):
            return gid
    return task.projects[0][0] if task.projects else None


def group_tasks(tasks: list[AsanaTask], projects: list[tuple[str, str]]) -> Groups:
    """Group tasks by Asana project: the configured projects in their order, then others.

    A task in several projects is listed once, under the first configured project it is
    in; a task in none of them goes under its own first project ("Other" without one).
    """
    configured = {gid: name for name, gid in projects}
    groups: dict[str, list[AsanaTask]] = {gid: [] for _, gid in projects}
    names = dict(configured)
    for task in tasks:
        gid = home_project(task, projects) or "other"
        names.setdefault(gid, dict(task.projects).get(gid, "Other"))
        groups.setdefault(gid, []).append(task)
    return [(names[gid], ts) for gid, ts in groups.items() if ts]


# Shown after the heading of a deploy to an earlier stage, so nobody reads it as released.
STAGE_NOTE = "not in production yet"


def format_notes(
    groups: Groups,
    other_prs: list[PullRequest],
    when: datetime,
    partly: Iterable[PartlyLive] = (),
    part: str = "",
    label: str = "",
) -> str:
    """The Slack message: date heading, then numbered task titles linked to Asana.
    A deploy to an earlier stage (such as stg) says so in its heading: its label."""
    date = f"{when.day} {when:%b}"
    lines = [f"*{label} {date}*{part} · {STAGE_NOTE}" if label else f"*{date}*{part}"]
    for project, tasks in groups:
        lines += ["", f"*{slack_escape(project)}*"]
        lines += [f"{i}. {slack_link(t.url, t.name)}" for i, t in enumerate(tasks, 1)]
    partly = list(partly)
    if partly:
        lines += ["", "*Partly live* (more of the task is still to come)"]
        lines += [
            f"{i}. {slack_link(p.task.url, p.task.name)}: "
            + ", ".join(_part_text(label, slack_link(url, text) if url else slack_escape(text))
                        for label, text, url in p.parts)
            for i, p in enumerate(partly, 1)
        ]
    if other_prs:
        lines += ["", "*Other changes*"]
        lines += [
            f"{i}. {slack_link(pr.url, f'#{pr.number} {pr.title}')}"
            for i, pr in enumerate(other_prs, 1)
        ]
    return "\n".join(lines)


def format_plain(
    groups: Groups,
    other_prs: list[PullRequest],
    when: datetime,
    partly: Iterable[PartlyLive] = (),
    label: str = "",
) -> str:
    """The same message as plain text, for dry runs and logs."""
    date = f"{when.day} {when:%b}"
    lines = [f"{label} {date} · {STAGE_NOTE}" if label else date]
    for project, tasks in groups:
        lines += ["", project] + [f"{i}. {t.name}\n   {t.url}" for i, t in enumerate(tasks, 1)]
    partly = list(partly)
    if partly:
        lines += ["", "Partly live (more of the task is still to come)"]
        lines += [f"{i}. {p.task.name}: " + ", ".join(f"{label} ({text})" if label else text for label, text, _ in p.parts)
                  for i, p in enumerate(partly, 1)]
    if other_prs:
        lines += ["", "Other changes"]
        lines += [f"{i}. #{pr.number} {pr.title}\n   {pr.url}" for i, pr in enumerate(other_prs, 1)]
    return "\n".join(lines)


# Slack cuts a message's text at 40,000 characters and still reports success, so long
# release notes are sent as several messages, split between tasks.
MAX_MESSAGE_CHARS = 35_000


@dataclass
class Batch:
    """The tasks, other PRs and partly live pieces of one Slack message."""

    groups: Groups
    other_prs: list[PullRequest]
    partly: list[PartlyLive]
    label: str = ""

    @property
    def tasks(self) -> list[AsanaTask]:
        return [t for _, ts in self.groups for t in ts]

    def text(self, when: datetime, part: str = "") -> str:
        return format_notes(self.groups, self.other_prs, when, self.partly, part, self.label)


def split_notes(
    groups: Groups,
    other_prs: list[PullRequest],
    partly: list[PartlyLive],
    when: datetime,
    limit: int | None = None,
    label: str = "",
) -> list[Batch]:
    """Split the release notes into messages of at most `limit` characters, between tasks."""
    limit = limit or MAX_MESSAGE_CHARS
    items = [("task", project, t) for project, ts in groups for t in ts]
    items += [("partly", "", p) for p in partly] + [("other", "", pr) for pr in other_prs]
    batches: list[Batch] = []
    current = Batch([], [], [], label)
    for kind, project, item in items:
        trial = Batch([(n, list(ts)) for n, ts in current.groups], list(current.other_prs),
                      list(current.partly), label)
        if kind == "task":
            if trial.groups and trial.groups[-1][0] == project:
                trial.groups[-1][1].append(item)
            else:
                trial.groups.append((project, [item]))
        elif kind == "partly":
            trial.partly.append(item)
        else:
            trial.other_prs.append(item)
        if len(trial.text(when, " (99/99)")) > limit and (current.groups or current.partly or current.other_prs):
            batches.append(current)
            current = Batch([], [], [], label)
            if kind == "task":
                current.groups.append((project, [item]))
            elif kind == "partly":
                current.partly.append(item)
            else:
                current.other_prs.append(item)
        else:
            current = trial
    if current.groups or current.partly or current.other_prs:
        batches.append(current)
    return batches


def post_batches(
    slack: Slack, channel: str, batches: list[Batch], when: datetime, after_each: Callable[[Batch], None], log: Log
) -> None:
    """Post each message, then run `after_each` for it (Asana updates), so a failure part way
    leaves only the unposted messages to retry. The first failure raises."""
    for i, batch in enumerate(batches, 1):
        part = f" ({i}/{len(batches)})" if len(batches) > 1 else ""
        try:
            warning = slack.post(channel, batch.text(when, part))
        except ReleaseNotesError as e:
            if i == 1:
                raise
            raise ReleaseNotesError(
                f"{e}. Posted {i - 1} of {len(batches)} messages and updated their tasks; the "
                "rest were not posted."
            ) from None
        if warning:
            log(f"Slack warning on message {i}: {warning}")
        after_each(batch)
