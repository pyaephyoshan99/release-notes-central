"""Digest mode: post every task waiting in the Released sections in one message."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .ai.linking import CANDIDATE_DAYS, LIVE_PART_COMMENT
from .clients.asana import Asana
from .clients.slack import Slack
from .config import Config, Log, require
from .errors import ReleaseNotesError
from .formatting import Batch, format_plain, group_tasks, post_batches, split_notes
from .links import clean_label
from .models import AsanaTask, PartlyLive


def waiting_tasks(cfg: Config, asana: Asana) -> tuple[list[AsanaTask], list[str]]:
    """The tasks in the released sections of the configured projects that have not been
    posted yet (no posted tag), each once; and the projects that have no such section."""
    if not cfg.projects:
        raise ReleaseNotesError("Missing setting ASANA_PROJECTS.")
    tasks: dict[str, AsanaTask] = {}
    problems: list[str] = []
    for name, gid in cfg.projects:
        section = asana.section(gid, cfg.released_section)
        if not section:
            problems.append(f"{name}: no section '{cfg.released_section}'")
            continue
        for task in asana.section_tasks(section):
            if cfg.posted_tag not in task.tags:
                tasks.setdefault(task.gid, task)
    return list(tasks.values()), problems


def waiting_partly_live(
    cfg: Config, asana: Asana, finished: set[str], now: datetime
) -> tuple[list[PartlyLive], list[AsanaTask], list[AsanaTask]]:
    """Digest: the tasks of the configured projects tagged partly live. Return those to list,
    with the pieces live so far (from the bot's "Part of this task is live" comments); those
    finished since (only to untag); and those with no such comment yet (left tagged)."""
    since = (now - timedelta(days=CANDIDATE_DAYS)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    found: dict[str, AsanaTask] = {}
    for _, gid in cfg.projects:
        for c in asana.open_tasks(gid, since):
            if cfg.partial_tag in c.task.tags:
                found.setdefault(c.task.gid, c.task)
    out: list[PartlyLive] = []
    done: list[AsanaTask] = []
    no_details: list[AsanaTask] = []
    for task in found.values():
        if task.gid in finished or cfg.posted_tag in task.tags:
            done.append(task)  # finished now: listed as released, only untag it
            continue
        parts: list[tuple[str, str]] = []
        for text in asana.task_comments(task.gid):
            m = LIVE_PART_COMMENT.match(text)
            if m:
                url = re.search(r"^(https://\S+)", text, re.MULTILINE)
                parts.append((clean_label(m.group(1)), f"#{m['number']} {m['title']}",
                              url.group(1) if url else ""))
        if parts:
            out.append(PartlyLive(task, tuple(dict.fromkeys(parts))))
        else:
            no_details.append(task)
    return out, done, no_details


def untag_partly_live(cfg: Config, asana: Asana, tasks: list[AsanaTask]) -> list[str]:
    """Remove the partly live tag; return what failed."""
    try:
        tag = asana.tag_gid(tasks[0].workspace, cfg.partial_tag)
    except ReleaseNotesError as e:
        return [f"could not find tag '{cfg.partial_tag}': {e}"]
    problems: list[str] = []
    for task in tasks:
        try:
            asana.remove_tag(task.gid, tag)
        except ReleaseNotesError as e:
            problems.append(f"{task.name}: {e}")
    return problems


def tag_as_posted(cfg: Config, asana: Asana, tasks: list[AsanaTask]) -> list[str]:
    """Tag the tasks as posted; return what failed."""
    try:
        tag = asana.tag_gid(tasks[0].workspace, cfg.posted_tag)
    except ReleaseNotesError as e:
        return [f"could not find or create tag '{cfg.posted_tag}': {e}"]
    problems: list[str] = []
    for task in tasks:
        try:
            asana.add_tag(task.gid, tag)
        except ReleaseNotesError as e:
            problems.append(f"{task.name}: {e}")
    return problems


def run_digest(
    cfg: Config,
    asana: Asana,
    slack: Slack | None,
    now: datetime,
    dry_run: bool,
    log: Log = print,
) -> int:
    """Post every task waiting in the released sections, in one message, then tag them.

    A failed post changes nothing, so the next digest posts them. Needs no GitHub access.
    """
    tasks, problems = waiting_tasks(cfg, asana)
    for p in problems:
        log(f"Skipped {p}.")
    groups = group_tasks(tasks, cfg.projects)
    when = now.astimezone(ZoneInfo(cfg.timezone))
    partly, finished, no_details = (waiting_partly_live(cfg, asana, {t.gid for t in tasks}, now)
                                    if cfg.announce_partial else ([], [], []))
    for t in no_details:
        log(f"'{t.name}' is tagged '{cfg.partial_tag}' but has no 'part of this task is live' "
            "comment yet; it stays tagged for the next digest.")

    if not groups and not partly:
        log("Nothing new to post: no untagged tasks in the released sections.")
    elif dry_run:
        log(f"DRY RUN: would post {len(tasks)} task(s) to {cfg.channel or '(no channel set)'}:\n")
        log(format_plain(groups, [], when, partly))
        log("")
        log(f"DRY RUN: would tag them '{cfg.posted_tag}'.")
    else:
        if slack is None:
            raise ReleaseNotesError("Missing setting SLACK_BOT_TOKEN. Nothing was changed.")
        channel = cfg.channel or require("RELEASE_NOTES_CHANNEL")
        posted: list[Batch] = []

        def mark(batch: Batch) -> None:
            # Right after each message, so a later failure leaves only unposted tasks waiting.
            posted.append(batch)
            if batch.tasks:
                failed = tag_as_posted(cfg, asana, batch.tasks)
                log(f"Tagged {len(batch.tasks) - len(failed)} task(s) '{cfg.posted_tag}'.")
                problems.extend(f"not tagged, so it may be posted again: {f}" for f in failed)
            if batch.partly:
                failed = untag_partly_live(cfg, asana, [p.task for p in batch.partly])
                problems.extend(f"still tagged '{cfg.partial_tag}', so it may be listed again: {f}"
                                for f in failed)

        batches = split_notes(groups, [], partly, when)
        try:
            post_batches(slack, channel, batches, when, mark, log)
        except ReleaseNotesError as e:
            raise ReleaseNotesError(
                f"{e}. The next digest posts the rest." if posted
                else f"{e}. Nothing was changed, so the next digest will post these tasks."
            ) from None
        log(f"Posted {len(tasks)} task(s) to Slack" + (f", and {len(partly)} partly live" if partly else "")
            + (f", in {len(batches)} messages." if len(batches) > 1 else "."))
    if finished and not dry_run:
        # Finished since they were tagged: listed as released, so drop the partly live tag.
        failed = untag_partly_live(cfg, asana, finished)
        problems += [f"still tagged '{cfg.partial_tag}': {f}" for f in failed]
    if problems:
        raise ReleaseNotesError("Digest problems:\n" + "\n".join(f"- {p}" for p in problems))
    return 0


def run_digest_init(cfg: Config, asana: Asana, dry_run: bool, log: Log = print) -> int:
    """Mark the tasks already in the released sections as posted, without posting them,
    so the first digest posts only tasks released from now on."""
    tasks, problems = waiting_tasks(cfg, asana)
    if problems:
        raise ReleaseNotesError("; ".join(problems))
    if not tasks:
        log("Nothing to mark: every task in the released sections is already tagged.")
        return 0
    if dry_run:
        log(f"DRY RUN: would tag {len(tasks)} task(s) '{cfg.posted_tag}' without posting them:")
        for t in tasks:
            log(f"  {t.name}")
        return 0
    failed = tag_as_posted(cfg, asana, tasks)
    if failed:
        raise ReleaseNotesError("Some tasks could not be tagged:\n" + "\n".join(f"- {f}" for f in failed))
    log(f"Tagged {len(tasks)} task(s) '{cfg.posted_tag}' without posting them. "
        "The next digest posts only tasks released from now on.")
    return 0
