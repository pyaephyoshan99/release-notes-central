"""After a production deploy: post the released tasks and update Asana."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .ai.linking import ai_link_prs, note_ai_links
from .clients.asana import Asana, fetch_tasks
from .clients.github import GitHub, merged_pulls
from .clients.slack import Slack, send_alert
from .config import Config, Log, require, skip_reason
from .errors import ReleaseNotesError
from .formatting import (
    Batch,
    format_plain,
    group_tasks,
    home_project,
    post_batches,
    slack_escape,
    slack_link,
    split_notes,
)
from .links import clean_label
from .models import AiMatch, AsanaTask, Groups, PartlyLive, PrClues, PullRequest


def run_init(cfg: Config, github: GitHub, dry_run: bool, log: Log = print) -> int:
    """Point the marker tag at the deployed commit, without posting anything."""
    sha = cfg.deployed_sha or require("DEPLOYED_SHA")
    current = github.tag_sha(cfg.marker_tag)
    if dry_run:
        log(f"DRY RUN: would set tag {cfg.marker_tag} to {sha[:7]} (now: {(current or 'none')[:7]}).")
        return 0
    github.set_tag(cfg.marker_tag, sha)
    stage = cfg.stage or "production"
    log(f"Set tag {cfg.marker_tag} to {sha[:7]}. The next {stage} deploy posts from here.")
    return 0


def run_deploy(
    cfg: Config,
    github: GitHub,
    asana: Asana,
    slack: Slack | None,
    now: datetime,
    dry_run: bool,
    log: Log = print,
    matcher=None,
) -> int:
    """Post the release notes for one production deploy. See the module docstring.

    With a matcher, pull requests without an Asana link are matched to their tasks by AI.
    A task linked only with "(part)" is not moved: it gets a comment that this part is live.
    Deployed pull requests left without a task are reported to the alert channel.
    """
    reason = skip_reason(cfg)
    if reason:
        log(reason)
        return 0
    if cfg.mode == "digest" and not cfg.move_tasks:
        raise ReleaseNotesError(
            "Digest mode needs MOVE_TASKS=true: the digest posts the tasks that deploys move to "
            f"'{cfg.released_section}'. Nothing was changed."
        )
    deployed = cfg.deployed_sha or require("DEPLOYED_SHA")

    previous = cfg.previous_sha or github.tag_sha(cfg.marker_tag)
    if previous is None:
        raise ReleaseNotesError(
            f"No tag {cfg.marker_tag}, so the previous production commit is unknown. "
            "Run `python -m release_notes --init` once; nothing was posted."
        )

    status, commits = github.compare(previous, deployed)
    if status == "identical":
        log(f"Skipping: {deployed[:7]} is already the production commit (a redeploy).")
        return 0
    if status == "behind":
        log(f"Skipping: {deployed[:7]} is older than {cfg.marker_tag} {previous[:7]} (a rollback).")
        return 0
    if status == "diverged":
        log(f"Note: {deployed[:7]} is not a descendant of {previous[:7]}; using its new commits.")
    log(f"{len(commits)} commit(s) since {previous[:7]}.")

    pulls = merged_pulls(github, commits)
    linked = [pr for pr in pulls if pr.asana_task_ids and not pr.no_task]
    for pr in pulls:
        if pr.no_task:
            log(f"PR #{pr.number} has no task (Asana: none): {pr.title}")
    unlinked = [pr for pr in pulls if not pr.asana_task_ids and not pr.no_task]
    ai_links: dict[int, AiMatch] = {}
    guesses: dict[int, str] = {}
    if matcher is not None and unlinked:
        # A failure here stops the run before anything changes, so the next deploy retries.
        ai_links, guesses = ai_link_prs(cfg, github, asana, matcher, unlinked, now, log,
                                        deployed=deployed, in_deploy={pr.number for pr in pulls})
        unlinked = [pr for pr in unlinked if pr.number not in ai_links]
    for pr in unlinked:
        log(f"PR #{pr.number} has no Asana task: {pr.title}")

    # A task is released when a deployed PR links it without "(part)", or the AI linked it.
    final_ids = [gid for pr in linked for gid in pr.asana_task_ids if gid not in pr.partial_task_ids]
    final_ids += [gid for m in ai_links.values() if not m.partial for gid in m.task_ids]
    by_number = {pr.number: pr for pr in pulls}
    partial_prs: dict[str, list[PullRequest]] = {}
    for pr in linked:
        for gid in pr.asana_task_ids:
            if gid in pr.partial_task_ids and gid not in final_ids:
                partial_prs.setdefault(gid, []).append(pr)
    for m in ai_links.values():
        if m.partial:
            for gid in m.task_ids:
                if gid not in final_ids:
                    partial_prs.setdefault(gid, []).append(by_number[m.pr_number])

    tasks, missing = fetch_tasks(asana, final_ids)
    for gid in missing:
        log(f"Asana task {gid} could not be read (deleted, or not visible to the token); skipped.")
    fresh = [t for t in tasks if cfg.posted_tag not in t.tags]
    for t in tasks:
        if cfg.posted_tag in t.tags:
            log(f"Already announced ({cfg.posted_tag}): {t.name}")
    for gid, prs in partial_prs.items():
        log(f"Task {gid}: PR {', '.join(f'#{pr.number}' for pr in prs)} is only part of it; "
            "the task is not moved.")

    labels = part_labels(cfg, github, matcher, partial_prs, ai_links, log)
    partly = partly_live(cfg, asana, partial_prs, labels, log) if cfg.announce_partial else []

    groups = group_tasks(fresh, cfg.projects)
    if cfg.mode == "digest":
        # Record the pieces before the marker moves, comment first and tag second, so the
        # digest never finds a tag without the comment naming the piece. If either fails,
        # stop: the marker stays, and the next deploy tries again.
        failed = note_partial_releases(cfg, asana, partial_prs, dry_run, log, labels)
        if not failed:
            failed = tag_partly_live(cfg, asana, [p.task for p in partly], dry_run, log)
        if failed:
            raise ReleaseNotesError(
                f"Could not record the partly live pieces for the digest. {cfg.marker_tag} was "
                "not moved; the next deploy tries again:\n" + "\n".join(f"- {f}" for f in failed)
            )
        code = queue_for_digest(cfg, github, asana, groups, deployed, dry_run, log)
        if not dry_run:
            note_ai_links(cfg, asana, ai_links, pulls, {t.gid for t in fresh}, log)
    else:
        code = _announce(cfg, github, asana, slack, groups, unlinked, ai_links, pulls, fresh,
                         deployed, now, dry_run, log, partly)
        for f in note_partial_releases(cfg, asana, partial_prs, dry_run, log, labels):
            log(f"Could not comment: {f}")
    report_unmatched(cfg, slack, unlinked, guesses, dry_run, log)
    return code


def _announce(
    cfg: Config,
    github: GitHub,
    asana: Asana,
    slack: Slack | None,
    groups: Groups,
    unlinked: list[PullRequest],
    ai_links: dict[int, AiMatch],
    pulls: list[PullRequest],
    fresh: list[AsanaTask],
    deployed: str,
    now: datetime,
    dry_run: bool,
    log: Log,
    partly: list[PartlyLive] = (),
) -> int:
    """Deploy mode: post the tasks to Slack, then move and tag them, then move the marker.
    A deploy to an earlier stage (such as stg) does the same with its own settings, headed by
    its label ("On stg")."""
    other_prs = unlinked if cfg.include_other_changes else []
    stage = cfg.stage or "production"
    when = now.astimezone(ZoneInfo(cfg.timezone))
    partly = list(partly)

    if not groups and not other_prs and not partly:
        log("No new tasks to announce.")
        if dry_run:
            log(f"DRY RUN: would move tag {cfg.marker_tag} to {deployed[:7]}.")
        else:
            github.set_tag(cfg.marker_tag, deployed)
        return 0

    count = sum(len(ts) for _, ts in groups)
    if dry_run:
        log(f"DRY RUN: would post {count} task(s) to {cfg.channel or '(no channel set)'}:\n")
        log(format_plain(groups, other_prs, when, partly, label=cfg.label))
        log("")
        if cfg.move_tasks:
            log(f"DRY RUN: would move them to '{cfg.released_section}' and tag them '{cfg.posted_tag}'.")
        log(f"DRY RUN: would move tag {cfg.marker_tag} to {deployed[:7]}.")
        return 0

    if slack is None:
        raise ReleaseNotesError("Missing setting SLACK_BOT_TOKEN. Nothing was changed.")
    channel = cfg.channel or require("RELEASE_NOTES_CHANNEL")
    problems: list[str] = []
    updated: set[str] = set()

    def update(batch: Batch) -> None:
        if cfg.move_tasks and batch.groups:
            problems.extend(update_asana(cfg, asana, batch.groups, log))
            updated.update(t.gid for t in batch.tasks)

    batches = split_notes(groups, other_prs, partly, when, label=cfg.label)
    try:
        post_batches(slack, channel, batches, when, update, log)
    except ReleaseNotesError as e:
        raise ReleaseNotesError(
            f"{e}. {cfg.marker_tag} was not moved, so the next {stage} deploy posts what is "
            "missing (posted tasks are tagged, so they are not posted again)."
            if updated else f"{e}. Nothing was changed, so the next {stage} deploy will try again."
        ) from None
    log(f"Posted {count} task(s) to Slack" + (f", and {len(partly)} partly live" if partly else "")
        + (f", in {len(batches)} messages." if len(batches) > 1 else "."))
    if updated:
        note_ai_links(cfg, asana, ai_links, pulls, updated, log)
    if not cfg.move_tasks:
        log("MOVE_TASKS is off: Asana was not changed.")

    github.set_tag(cfg.marker_tag, deployed)
    log(f"Moved tag {cfg.marker_tag} to {deployed[:7]}.")
    if problems:
        raise ReleaseNotesError(
            "Posted, but some Asana updates failed (an untagged task may be posted again):\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    return 0


def part_labels(
    cfg: Config,
    github: GitHub,
    matcher,
    partial_prs: dict[str, list[PullRequest]],
    ai_links: dict[int, "AiMatch"],
    log: Log,
) -> dict[int, str]:
    """The part each partly released pull request changes ("Frontend"...): as its description
    names it, else as the AI said when it linked it. For the rest (links pasted by people),
    ask the AI once, briefly; if that fails, they go without a label."""
    prs = {pr.number: pr for prs in partial_prs.values() for pr in prs}
    labels: dict[int, str] = {}
    for number, pr in prs.items():
        label = pr.part_label or (clean_label(ai_links[number].part) if number in ai_links else "")
        if label:
            labels[number] = label
    missing = [pr for n, pr in prs.items() if n not in labels]
    if missing and matcher is not None and hasattr(matcher, "parts"):
        try:
            clues = [PrClues(pr, github.pull_files(pr.number), github.pull_commit_messages(pr.number),
                             cfg.repository) for pr in missing]
            for number, label in matcher.parts(clues).items():
                if clean_label(label) and number in prs:
                    labels[number] = clean_label(label)
        except ReleaseNotesError as e:
            log(f"AI: could not name the part of PR(s) {', '.join(f'#{pr.number}' for pr in missing)} "
                f"({e}); they are listed without it.")
    return labels


def note_partial_releases(
    cfg: Config,
    asana: Asana,
    partial_prs: dict[str, list[PullRequest]],
    dry_run: bool,
    log: Log,
    labels: dict[int, str] | None = None,
) -> list[str]:
    """Comment on each task that only part of shipped, so its timeline shows what is live.
    Return what failed."""
    failed: list[str] = []
    if partial_prs and not cfg.move_tasks:
        log("MOVE_TASKS is off: no 'part of this task is live' comments in Asana.")
        return failed
    for gid, prs in partial_prs.items():
        for pr in prs:
            label = (labels or {}).get(pr.number, "")
            where = f"on {cfg.stage}" if cfg.stage else "live in production"
            text = (
                f"Part of this task is {where}" + (f" ({label})" if label else "")
                + f": pull request #{pr.number} in "
                f"{cfg.repository}: {pr.title}\n{pr.url}\n"
                "It is marked as only part of the task, so the task stays where it is. It moves "
                f"to '{cfg.released_section}' when a pull request that completes it is deployed"
                + (f" to {cfg.stage}." if cfg.stage else ".")
            )
            if dry_run:
                log(f"DRY RUN: would comment on task {gid}: PR #{pr.number} is live (part).")
                continue
            try:
                asana.comment(gid, text)
            except ReleaseNotesError as e:
                failed.append(f"task {gid}, PR #{pr.number}: {e}")
    return failed


def partly_live(
    cfg: Config,
    asana: Asana,
    partial_prs: dict[str, list[PullRequest]],
    labels: dict[int, str],
    log: Log,
) -> list[PartlyLive]:
    """The tasks only part of which was deployed, with those pull requests, for the message.
    Tasks already announced as finished are left out."""
    tasks, missing = fetch_tasks(asana, partial_prs)
    for gid in missing:
        log(f"Asana task {gid} could not be read; not listed as partly live.")
    return [
        PartlyLive(t, tuple((labels.get(pr.number, ""), f"#{pr.number} {pr.title}", pr.url)
                            for pr in partial_prs[t.gid]))
        for t in tasks
        if cfg.posted_tag not in t.tags
    ]


def tag_partly_live(cfg: Config, asana: Asana, tasks: list[AsanaTask], dry_run: bool, log: Log) -> list[str]:
    """Digest mode: tag the tasks partly live, so the next digest lists them. Return what failed."""
    if not tasks:
        return []
    if dry_run:
        log(f"DRY RUN: would tag {len(tasks)} task(s) '{cfg.partial_tag}' for the next digest.")
        return []
    try:
        tag = asana.tag_gid(tasks[0].workspace, cfg.partial_tag)
    except ReleaseNotesError as e:
        return [f"could not find or create tag '{cfg.partial_tag}': {e}"]
    failed: list[str] = []
    for t in tasks:
        try:
            asana.add_tag(t.gid, tag)
        except ReleaseNotesError as e:
            failed.append(f"{t.name}: {e}")
    if not failed:
        log(f"Tagged {len(tasks)} task(s) '{cfg.partial_tag}'. The next digest lists them as partly live.")
    return failed


def report_unmatched(
    cfg: Config,
    slack: Slack | None,
    unlinked: list[PullRequest],
    guesses: dict[int, str],
    dry_run: bool,
    log: Log,
) -> None:
    """Tell the alert channel about deployed pull requests that have no task, with the AI's
    best guess, so someone can link them while the change is fresh. Best effort."""
    if not unlinked or not cfg.alert_unmatched:
        return
    lines = [f"{len(unlinked)} deployed PR(s) in {cfg.repository} have no Asana task. "
             "Paste the task link in the PR (or move the task by hand), or write \"Asana: none\" "
             "if there is no task:"]
    for pr in unlinked:
        guess = guesses.get(pr.number)
        line = f"• {slack_link(pr.url, f'#{pr.number} {pr.title}')}"
        lines.append(line + (f": best guess {slack_escape(guess)}" if guess else ""))
    text = "\n".join(lines)
    if dry_run:
        log("DRY RUN: would alert:\n" + text)
        return
    send_alert(slack, cfg.alert_channel, text)


def update_asana(
    cfg: Config, asana: Asana, groups: Groups, log: Log, tag_them: bool = True
) -> list[str]:
    """Move the tasks to the released section (and tag them as posted); return what failed."""
    tasks = [t for _, ts in groups for t in ts]
    tag = None
    if tag_them:
        try:
            tag = asana.tag_gid(tasks[0].workspace, cfg.posted_tag)
        except ReleaseNotesError as e:
            return [f"could not find or create tag '{cfg.posted_tag}': {e}"]
    problems: list[str] = []
    for task in tasks:
        project = home_project(task, cfg.projects)
        try:
            section = asana.section(project, cfg.released_section) if project else None
            if section:
                asana.move_to_section(task.gid, section)
            else:
                problems.append(f"{task.name}: no section '{cfg.released_section}' to move it to")
            if tag:
                asana.add_tag(task.gid, tag)
        except ReleaseNotesError as e:
            problems.append(f"{task.name}: {e}")
    log(f"Updated {len(tasks)} task(s) in Asana, {len(problems)} problem(s).")
    return problems


def queue_for_digest(
    cfg: Config,
    github: GitHub,
    asana: Asana,
    groups: Groups,
    deployed: str,
    dry_run: bool,
    log: Log,
) -> int:
    """Digest mode, on a deploy: move the deployed tasks to the released section now, post
    nothing. The scheduled digest posts them. If a move fails, the marker tag stays, so the
    next deploy tries again."""
    tasks = [t for _, ts in groups for t in ts]
    if dry_run:
        for t in tasks:
            log(f"DRY RUN: would move to '{cfg.released_section}': {t.name}")
        log(f"DRY RUN: would move tag {cfg.marker_tag} to {deployed[:7]}. Nothing is posted "
            "now: the next digest posts these tasks.")
        return 0
    if tasks:
        problems = update_asana(cfg, asana, groups, log, tag_them=False)
        if problems:
            raise ReleaseNotesError(
                f"Some tasks could not be moved to '{cfg.released_section}', so the digest "
                f"would miss them. {cfg.marker_tag} was not moved; the next deploy tries again:\n"
                + "\n".join(f"- {p}" for p in problems)
            )
        log(f"Moved {len(tasks)} task(s) to '{cfg.released_section}'. "
            "The next digest posts them.")
    else:
        log("No new tasks to move.")
    github.set_tag(cfg.marker_tag, deployed)
    log(f"Moved tag {cfg.marker_tag} to {deployed[:7]}.")
    return 0
