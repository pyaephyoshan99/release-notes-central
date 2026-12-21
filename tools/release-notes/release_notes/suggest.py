"""When a pull request is opened: write the suggested Asana task into it."""

from __future__ import annotations

import re
from datetime import datetime

from .ai.linking import ai_link_prs
from .clients.asana import Asana, fetch_tasks
from .clients.github import GitHub
from .config import Config, Log
from .links import NO_TASK_BOX, clean_label, part_box
from .models import AiMatch, AsanaTask

SUGGESTION_START = "<!-- release-notes-bot:start -->"


SUGGESTION_END = "<!-- release-notes-bot:end -->"


# The template's empty line, e.g. "Asana: <!-- paste the task link... -->".
_EMPTY_ASANA_LINE = re.compile(r"^[ \t]*asana[ \t]*:[ \t]*(?:<!--.*?-->)?[ \t]*$",
                               re.IGNORECASE | re.MULTILINE)


HOW_TO_FIX = "> Wrong task? Replace the link. Otherwise just tick a box if it applies: no need to edit."


def _md(text: str) -> str:
    """One line of plain text, safe inside the PR description and its HTML comments."""
    return " ".join(text.split()).replace("<", "&lt;").replace(">", "&gt;")


READY_HINT = "> When the Asana line is right, click **Ready for review**."


READY_REMINDER = (
    "🤖 This PR is ready for review, but its Asana task is not confirmed yet "
    "(the description still says `Asana: ?`).\n\n"
    f"Before merging, paste the task link after `Asana:`, or tick **{NO_TASK_BOX}** if it has "
    "none. Otherwise, when it is deployed, the task is not moved to Released and the PR is "
    "reported as unmatched."
)


def suggestion_block(
    match: AiMatch | None, tasks: list[AsanaTask], guess: str | None, draft: bool = False
) -> str:
    """The lines the bot puts in the PR description: the suggested link, or a request for one.
    On a draft PR they end with a reminder to click Ready for review once it is right."""
    if match and tasks:
        names = ", ".join(f'"{_md(t.name)}"' for t in tasks)
        note = f"> 🤖 Suggested by AI ({match.confidence}): {names}. {_md(match.reason)}"
        if match.partial:
            note += " AI thinks this PR is only part of the task, so that box is ticked: untick it if this PR completes the task."
        if match.partial and clean_label(match.part):
            note += f" The part in brackets ({_md(match.part)}) is how Slack names this piece: edit the word if it is wrong."
        body = [
            *(f"Asana: {t.url}" for t in tasks),
            f"- [{'x' if match.partial else ' '}] {part_box(match.part)}",
            f"- [ ] {NO_TASK_BOX}",
            "",
            note,
            HOW_TO_FIX,
        ]
    else:
        note = "> 🤖 AI found no confident match."
        if guess:
            note += f" Best guess: {_md(guess)}"
        body = ["Asana: ?", f"- [ ] {NO_TASK_BOX}", "", note,
                "> Paste the task link after `Asana:`, or tick the box if this PR has no task."]
    if draft:
        body.append(READY_HINT)
    return "\n".join([SUGGESTION_START, *body, SUGGESTION_END])


def put_suggestion(body: str, block: str) -> str:
    """Put the block in the description: in place of an earlier one, else of the template's
    empty "Asana:" line, else at the end. The rest of the description is kept."""
    start, end = body.find(SUGGESTION_START), body.find(SUGGESTION_END)
    if start != -1 and end > start:
        return body[:start] + block + body[end + len(SUGGESTION_END):]
    m = _EMPTY_ASANA_LINE.search(body)
    if m:
        return body[:m.start()] + block + body[m.end():]
    return (body.rstrip() + "\n\n" if body.strip() else "") + block


def run_suggest(
    cfg: Config,
    github: GitHub,
    asana: Asana,
    matcher,
    number: int,
    title_changed: bool,
    now: datetime,
    dry_run: bool,
    log: Log = print,
    action: str = "",
) -> int:
    """When a PR is opened or edited without an Asana link, write the AI's suggested task
    into its description, for the author to check before merging. Never overwrites a link
    or "Asana: none" written by a person.

    The intended flow: open the PR as a draft, check the suggestion, then click Ready for
    review. If a PR becomes ready while it still says "Asana: ?", the bot comments a reminder."""
    pr = github.pull(number)
    if pr.state and pr.state != "open":
        log(f"PR #{number} is {pr.state}; nothing to do.")
        return 0
    if pr.asana_task_ids:
        log(f"PR #{number} already links its task; nothing to do.")
        return 0
    if pr.no_task:
        log(f"PR #{number} says it has no task (Asana: none); nothing to do.")
        return 0
    if action == "ready_for_review" and SUGGESTION_START in pr.body:
        # Marked ready while still "Asana: ?": remind the author, without asking the AI again.
        if dry_run:
            log(f"DRY RUN: would remind PR #{number} that its task is not confirmed.")
        else:
            github.comment_on_pull(number, READY_REMINDER)
            log(f"PR #{number} is ready for review without a task; commented a reminder.")
        return 0
    if SUGGESTION_START in pr.body and not title_changed:
        # Already answered; asking again on every description edit would only cost money.
        log(f"PR #{number} already has a suggestion; change the title or paste a link.")
        return 0
    if matcher is None:
        log("AI matching is off (no ANTHROPIC_API_KEY, or AI_MATCHING=false); nothing to do.")
        return 0

    used, guesses = ai_link_prs(cfg, github, asana, matcher, [pr], now, log)
    match = used.get(number)
    tasks: list[AsanaTask] = []
    if match:
        tasks, _ = fetch_tasks(asana, match.task_ids)
    block = suggestion_block(match, tasks, guesses.get(number), draft=pr.draft)
    if dry_run:
        log("DRY RUN: would write into the PR description:\n" + block)
        return 0
    latest = github.pull(number)
    if latest.body != pr.body:
        # The author edited the description while the AI was working: never overwrite that.
        log(f"PR #{number}'s description changed while the AI was working; not overwriting it. "
            "Change the title to ask again.")
        return 0
    github.set_pull_body(number, put_suggestion(pr.body, block))
    log(f"Wrote the suggestion into PR #{number}'s description.")
    return 0
