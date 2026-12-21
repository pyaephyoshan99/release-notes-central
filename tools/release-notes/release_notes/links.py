"""Reading Asana links, "(part)" marks and tick boxes from pull request text."""

from __future__ import annotations

import re

# https://app.asana.com/0/<project>/<task>, optionally ending in /f
_LINK_V0 = re.compile(r"https?://app\.asana\.com/0/\d+/(\d+)(?:/f)?(?![\d/])")


# https://app.asana.com/1/<workspace>/project/<project>/task/<task>
# https://app.asana.com/1/<workspace>/task/<task>
_LINK_V1 = re.compile(r"https?://app\.asana\.com/1/\d+/(?:project/\d+/)?task/(\d+)")


# A branch cannot hold a URL, so a branch may name the task by its ID: a run of 13 or more
# digits, such as asana-1209876543210987 or feature/1209876543210987-fix-login.
_BRANCH_TASK_ID = re.compile(r"(?<!\d)(\d{13,})(?!\d)")


# "Asana: none" on its own line: the pull request has no task (a refactor, a chore...).
_NO_TASK = re.compile(r"^[ \t]*asana[ \t]*:[ \t]*none\b", re.IGNORECASE | re.MULTILINE)


# "(part)" or "(partial)" right after a link: the pull request is only part of that task.
# It may name the part: "(part: Backend)".
_PART = re.compile(r"[ \t]*\((?:part|partial)(?:[ \t]*[:\-][ \t]*([^()\n]{1,40}))?\)", re.IGNORECASE)


# Checkboxes the bot writes into the PR description; GitHub lets people tick them in place.
PART_BOX = "Only part of this task: don't move it to Released when this PR is deployed"


NO_TASK_BOX = "This PR has no Asana task"


PART_TICKED = re.compile(r"^[ \t]*[-*][ \t]+\[[xX]\][ \t]+" + re.escape(PART_BOX.split(":")[0]),
                          re.MULTILINE)


NO_TASK_TICKED = re.compile(r"^[ \t]*[-*][ \t]+\[[xX]\][ \t]+" + re.escape(NO_TASK_BOX), re.MULTILINE)


# The part named in the box, ticked or not: "Only part of this task (Frontend): ...".
_PART_BOX_LABEL = re.compile(
    r"^[ \t]*[-*][ \t]+\[[ xX]\][ \t]+" + re.escape(PART_BOX.split(":")[0]) + r"[ \t]*\(([^()\n]{1,40})\)",
    re.MULTILINE,
)


# Which part of the product a pull request changes, as the AI names it. "Other" is not shown.
PART_LABELS = ("Frontend", "Backend", "Mobile", "Database", "Full stack", "Other")


def clean_label(label: str | None) -> str:
    """A part label fit to show: one short line; empty for none or "Other"."""
    label = " ".join((label or "").split())[:40]
    return "" if label.lower() in ("", "other", "none", "?") else label


def part_box(label: str = "") -> str:
    """The "only part" box text, naming the part when known."""
    head, rest = PART_BOX.split(":", 1)
    return f"{head} ({label}):{rest}" if clean_label(label) else PART_BOX


def part_label(*texts: str | None) -> str:
    """The part a pull request description names: in the "Only part" box, else in
    "(part: Backend)" after a link. Empty when none is named."""
    for text in texts:
        m = text and _PART_BOX_LABEL.search(text)
        if m and clean_label(m.group(1)):
            return clean_label(m.group(1))
    for text in texts:
        for m in _PART.finditer(text or ""):
            if clean_label(m.group(1)):
                return clean_label(m.group(1))
    return ""


def ticked(pattern: re.Pattern, *texts: str | None) -> bool:
    return any(text and pattern.search(text) for text in texts)


def says_no_task(*texts: str | None) -> bool:
    """True when a text has an "Asana: none" line."""
    return any(text and _NO_TASK.search(text) for text in texts)


def partial_task_ids(*texts: str | None) -> set[str]:
    """The tasks every link to which is followed by "(part)": this PR is only part of them."""
    marked: dict[str, bool] = {}
    for text in texts:
        if not text:
            continue
        for m in [*_LINK_V0.finditer(text), *_LINK_V1.finditer(text)]:
            is_part = bool(_PART.match(text, m.end()))
            marked[m.group(1)] = marked.get(m.group(1), True) and is_part
    return {gid for gid, part in marked.items() if part}


def asana_task_ids(*texts: str | None, branch: str | None = None) -> list[str]:
    """Return the Asana task IDs linked in the texts (and named in the branch), in order.

    Accepts the three Asana link formats; the same task twice counts once.
    """
    found: list[str] = []
    for text in texts:
        if not text:
            continue
        hits = sorted(
            [(m.start(), m.group(1)) for m in _LINK_V0.finditer(text)]
            + [(m.start(), m.group(1)) for m in _LINK_V1.finditer(text)]
        )
        found.extend(task_id for _, task_id in hits)
    if branch:
        found.extend(m.group(1) for m in _BRANCH_TASK_ID.finditer(branch))
    return list(dict.fromkeys(found))
