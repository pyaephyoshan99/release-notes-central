"""Using the AI matches: candidate tasks, earlier parts, comments on tasks."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from ..clients.asana import Asana
from ..clients.github import GitHub
from ..config import Config, Log
from ..errors import ReleaseNotesError
from ..links import clean_label
from ..models import AiMatch, Candidate, PrClues, PullRequest

CONFIDENCE = {"none": 0, "low": 1, "medium": 2, "high": 3}


# How far back completed tasks stay candidates (a task may be closed before it ships).
CANDIDATE_DAYS = 60


MAX_CANDIDATES = 400


def candidate_tasks(cfg: Config, asana: Asana, now: datetime) -> list[Candidate]:
    """Tasks of the configured projects that are not released or announced yet."""
    since = (now - timedelta(days=CANDIDATE_DAYS)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen: set[str] = set()
    out: list[Candidate] = []
    for _, gid in cfg.projects:
        for c in asana.open_tasks(gid, since):
            if c.task.gid in seen or cfg.posted_tag in c.task.tags:
                continue
            if c.section.strip().lower() == cfg.released_section.strip().lower():
                continue
            seen.add(c.task.gid)
            out.append(c)
    return out


def ai_link_prs(
    cfg: Config,
    github: GitHub,
    asana: Asana,
    matcher,
    prs: list[PullRequest],
    now: datetime,
    log: Log,
    deployed: str | None = None,
    in_deploy: set[int] = frozenset(),
) -> tuple[dict[int, AiMatch], dict[int, str]]:
    """Match pull requests that have no Asana link to their tasks. Return the matches used,
    by PR number, and the best guesses below cfg.ai_min_confidence (logged, not used), as
    text by PR number. At deploy, `deployed` is the production commit and `in_deploy` the
    pull requests it ships: only work that is in production counts as earlier pieces."""
    candidates = candidate_tasks(cfg, asana, now)
    if not candidates:
        log("AI matching: no open tasks in ASANA_PROJECTS to match against.")
        return {}, {}
    if len(candidates) > MAX_CANDIDATES:
        log(f"AI matching: {len(candidates)} open tasks; using the first {MAX_CANDIDATES}.")
        candidates = candidates[:MAX_CANDIDATES]
    clues = [
        PrClues(pr, github.pull_files(pr.number), github.pull_commit_messages(pr.number), cfg.repository)
        for pr in prs
    ]
    log(f"AI matching: {len(prs)} PR(s) without a link, {len(candidates)} candidate task(s).")
    names = {c.task.gid: c.task.name for c in candidates}
    numbers = {pr.number for pr in prs}
    used: dict[int, AiMatch] = {}
    guesses: dict[int, str] = {}
    for m in matcher.match(clues, candidates):
        if m.pr_number not in numbers:
            continue
        ids = tuple(dict.fromkeys(i for i in m.task_ids if i in names))
        if not ids or m.confidence == "none":
            log(f"AI: PR #{m.pr_number} matches no task. {m.reason}")
            continue
        found = ", ".join(names[i] for i in ids)
        if CONFIDENCE.get(m.confidence, 0) >= CONFIDENCE[cfg.ai_min_confidence]:
            used[m.pr_number] = replace(m, task_ids=ids)
            part = ", only part of it" if m.partial else ""
            log(f"AI: PR #{m.pr_number} -> {found} ({m.confidence}{part}). {m.reason}")
        else:
            log(f"AI: PR #{m.pr_number} might be {found} ({m.confidence}); not used, below "
                f"AI_MIN_CONFIDENCE={cfg.ai_min_confidence}. {m.reason}")
            guesses[m.pr_number] = f'"{found}" ({m.confidence}): {m.reason}'
    if any(m.partial for m in used.values()):
        by_gid = {c.task.gid: c for c in candidates}
        by_number = {clue.pr.number: clue for clue in clues}
        recheck_partial(cfg, github, asana, matcher, used, by_number, by_gid, log,
                        deployed=deployed, in_deploy=in_deploy)
    return used, guesses


# A bot comment on a task, e.g. "Part of this task is live in production: pull request #17 in
# acme/web: Add theme picker". It names work done in any repository.
# Since part labels, "...in production (Frontend): pull request..." also names the part.
LIVE_PART_COMMENT = re.compile(
    r"^Part of this task is live in production(?: \(([^()\n]{1,40})\))?: "
    r"pull request #(?P<number>\d+) in (?P<repo>[\w.-]+/[\w.-]+): (?P<title>[^\n]*)"
)


MAX_EARLIER_WORK = 10


def earlier_work(
    cfg: Config,
    recent: list[PullRequest],
    comments: list[str],
    task_gid: str,
    number: int,
    is_live: Callable[[PullRequest], bool] | None = None,
) -> list[str]:
    """Other pull requests already linked to the task, a line each: this repository's recent
    merged pull requests (they ship with or before this one), and the pieces the bot's "part of
    this task is live" comments show in production, from any repository. Open pull requests do
    not count: their work is not live yet."""
    out: dict[tuple[str, int], str] = {}
    for text in comments:
        m = LIVE_PART_COMMENT.match(text)
        if m:
            key = (m["repo"], int(m["number"]))
            label = f", {clean_label(m.group(1))}" if clean_label(m.group(1)) else ""
            out[key] = f"#{key[1]} in {key[0]} (live in production, marked only part{label}): {m['title']}"
    for pr in recent:
        key = (cfg.repository, pr.number)
        if pr.number == number or key in out or task_gid not in pr.asana_task_ids or pr.no_task:
            continue
        if not pr.merged_at:
            continue  # open, or closed without merging: not work that is (or will be) live
        if is_live is not None and not is_live(pr):
            continue  # at deploy: merged, but not in the production code (yet)
        part = ", marked only part" if task_gid in pr.partial_task_ids else ""
        if pr.part_label:
            part += f", {pr.part_label}"
        out[key] = f"#{pr.number} in {cfg.repository} (merged{part}): {pr.title}"
    return list(out.values())[:MAX_EARLIER_WORK]


def recheck_partial(
    cfg: Config,
    github: GitHub,
    asana: Asana,
    matcher,
    used: dict[int, AiMatch],
    clues: dict[int, PrClues],
    candidates: dict[str, Candidate],
    log: Log,
    deployed: str | None = None,
    in_deploy: set[int] = frozenset(),
) -> None:
    """The AI sees one pull request at a time, so it calls the last piece of a task "only
    part" too. For each such match whose task already has other pull requests, ask again with
    those shown, and keep the new answer on partial."""
    try:
        recent = github.recent_pulls()
    except ReleaseNotesError as e:
        log(f"AI: could not look for earlier pull requests ({e}); keeping 'only part'.")
        return
    comments: dict[str, list[str]] = {}
    is_live = None
    if deployed:
        live: dict[int, bool] = {}

        def is_live(pr: PullRequest) -> bool:
            """At deploy: shipped by this deploy, or already in the production code."""
            if pr.number not in live:
                try:
                    live[pr.number] = pr.number in in_deploy or bool(
                        pr.merge_sha and github.contains(pr.merge_sha, deployed))
                except ReleaseNotesError as e:
                    log(f"Could not check whether PR #{pr.number} is in production ({e}); not counted.")
                    live[pr.number] = False
            return live[pr.number]

    for number, m in list(used.items()):
        if not m.partial:
            continue
        shown: list[Candidate] = []
        for gid in m.task_ids:
            if gid not in comments:
                try:
                    comments[gid] = asana.task_comments(gid)
                except ReleaseNotesError as e:
                    log(f"Could not read the comments of task {gid}: {e}")
                    comments[gid] = []
            work = earlier_work(cfg, recent, comments[gid], gid, number, is_live)
            if work and gid in candidates:
                shown.append(replace(candidates[gid], earlier_work=tuple(work)))
        if not shown:
            continue
        try:
            again = next((a for a in matcher.match([clues[number]], shown) if a.pr_number == number), None)
        except ReleaseNotesError as e:
            log(f"AI: could not ask again about PR #{number} ({e}); keeping 'only part'.")
            continue
        if again is None or again.partial:
            log(f"AI: PR #{number} is still only part of the task, after seeing its earlier pull requests.")
            continue
        shown_ids = {c.task.gid for c in shown}
        if (
            shown_ids != set(m.task_ids)
            or not shown_ids <= set(again.task_ids)
            or CONFIDENCE.get(again.confidence, 0) < CONFIDENCE[cfg.ai_min_confidence]
        ):
            # Only a confident answer about the same task may release it; anything else keeps
            # the safe answer, "only part".
            log(f"AI: PR #{number} keeps 'only part': asked again, the AI did not confirm the same "
                f"task at {cfg.ai_min_confidence} confidence ({again.confidence}).")
            continue
        used[number] = replace(m, partial=False, reason=again.reason)
        log(f"AI: PR #{number} finishes the task, with its earlier pull requests. {again.reason}")


def note_ai_links(
    cfg: Config,
    asana: Asana,
    ai_links: dict[int, AiMatch],
    pulls: list[PullRequest],
    updated: set[str],
    log: Log,
) -> None:
    """Comment on each task the AI linked, so people can see why, and fix it if wrong."""
    by_number = {pr.number: pr for pr in pulls}
    for number, m in ai_links.items():
        pr = by_number[number]
        for gid in m.task_ids:
            if gid not in updated:
                continue
            text = (
                f"Linked automatically by AI to pull request #{pr.number} in {cfg.repository}: "
                f"{pr.title}\n{pr.url}\n"
                f"Confidence: {m.confidence}. Reason: {m.reason}\n"
                "If this is wrong, move the task back to its previous section and remove "
                "the release-noted tag if it has one."
            )
            try:
                asana.comment(gid, text)
            except ReleaseNotesError as e:
                log(f"Could not comment on task {gid}: {e}")
