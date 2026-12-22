"""Post grouped release notes to Slack after a production deploy (or a push to main).

What it does, run as the last step of the production deploy job:

1. Finds the previous production commit: the git tag `prod-deployed` (or PREVIOUS_SHA,
   when the deploy tool gives it).
2. Lists the commits from there to the deployed commit, and their merged pull requests.
3. Reads the Asana task links from each PR's title, description and branch name.
4. Fetches the tasks from Asana, skipping those already tagged `release-noted`.
5. Posts one grouped message to Slack, in the team's usual format.
6. Only after a successful post: moves the tasks to "Released - Prd Deployed", tags them
   `release-noted` (both only with MOVE_TASKS=true), and moves `prod-deployed` to the
   deployed commit.

Rules: production only (DEPLOY_ENV=production); a rollback or redeploy posts nothing; a
failure alerts RELEASE_NOTES_ALERT_CHANNEL and changes nothing, so the next deploy retries.

Digest mode (RELEASE_NOTES_MODE=digest), for many repositories and one message a week:
a deploy only moves its tasks to "Released - Prd Deployed" and posts nothing. On a schedule,
`--digest` posts every task waiting in the released sections of ASANA_PROJECTS that is not
tagged `release-noted` yet, in one message, then tags them. Asana is the waiting list, so
the repositories share nothing else.

Partial releases: a pull request marked "only part" of its task (the box, or "(part)" after
the link) leaves the task where it is, with a comment. The message lists it under "Partly
live" (in digest mode, the task is tagged `partly-live` until the digest lists it);
ANNOUNCE_PARTIAL=false turns that off. The task moves when the last piece is deployed.

AI matching (when ANTHROPIC_API_KEY is set): a deployed pull request with no Asana link is
matched to its task by Claude, from the PR's title, description, branch, commits and changed
files and the open tasks of ASANA_PROJECTS. Only matches at AI_MIN_CONFIDENCE (default
high) or above are used; each one leaves a comment on the task saying which PR and why.

Usage (from tools/release-notes, or with it on PYTHONPATH):
    python -m release_notes --dry-run     # print what would be posted; change nothing
    python -m release_notes               # post, then update Asana and the git tag
    python -m release_notes --init        # first run: set prod-deployed, post nothing
    python -m release_notes --digest      # post every task waiting in the released sections
    python -m release_notes --digest --init   # once: mark the tasks there now as posted
    python -m release_notes --suggest 42  # suggest the Asana task in pull request #42

Where things are:
    cli.py          command line (main)
    deploy.py       after a production deploy: post, then update Asana and the git tag
    digest.py       digest mode: one message for everything waiting in Released
    suggest.py      on a new pull request: write the suggested Asana task into it
    formatting.py   grouping by project and writing the Slack message
    links.py        reading Asana links, "(part)" and tick boxes from PR text
    models.py       pull requests, Asana tasks, AI matches
    config.py       settings (environment variables, .env)
    environments.py RELEASE_NOTES_ENVIRONMENTS: stg, prd... and what each deploy does
    errors.py       ReleaseNotesError
    clients/        GitHub, Asana and Slack APIs (http.py: retries)
    ai/             Claude: prompts.py, matcher.py (API client), linking.py (using matches)
"""

from __future__ import annotations

from .ai.linking import ai_link_prs, earlier_work
from .ai.matcher import AI_MODEL, ClaudeMatcher
from .ai.prompts import MATCH_SCHEMA, match_prompt, parse_matches
from .cli import main
from .clients.asana import Asana, fetch_tasks
from .clients.github import GitHub, merged_pulls
from .clients.http import RETRY, ApiSession
from .clients.slack import Slack, send_alert
from .config import Config, load_env_file, parse_projects, require, setting, skip_reason
from .deploy import run_deploy, run_init
from .digest import run_digest, run_digest_init
from .errors import ReleaseNotesError
from .formatting import (
    MAX_MESSAGE_CHARS,
    format_notes,
    format_plain,
    group_tasks,
    slack_escape,
    slack_link,
    split_notes,
)
from .links import (
    NO_TASK_BOX,
    PART_BOX,
    PART_LABELS,
    asana_task_ids,
    clean_label,
    part_box,
    part_label,
    partial_task_ids,
    says_no_task,
)
from .models import AiMatch, AsanaTask, Candidate, PartlyLive, PrClues, PullRequest
from .suggest import SUGGESTION_END, SUGGESTION_START, put_suggestion, run_suggest

__all__ = [
    "ReleaseNotesError",
    "Config",
    "load_env_file",
    "parse_projects",
    "require",
    "setting",
    "skip_reason",
    "NO_TASK_BOX",
    "PART_BOX",
    "PART_LABELS",
    "asana_task_ids",
    "clean_label",
    "part_box",
    "part_label",
    "partial_task_ids",
    "says_no_task",
    "AiMatch",
    "AsanaTask",
    "Candidate",
    "PartlyLive",
    "PrClues",
    "PullRequest",
    "RETRY",
    "ApiSession",
    "GitHub",
    "merged_pulls",
    "Asana",
    "fetch_tasks",
    "Slack",
    "send_alert",
    "MAX_MESSAGE_CHARS",
    "format_notes",
    "format_plain",
    "group_tasks",
    "slack_escape",
    "slack_link",
    "split_notes",
    "MATCH_SCHEMA",
    "match_prompt",
    "parse_matches",
    "AI_MODEL",
    "ClaudeMatcher",
    "ai_link_prs",
    "earlier_work",
    "run_deploy",
    "run_init",
    "run_digest",
    "run_digest_init",
    "SUGGESTION_END",
    "SUGGESTION_START",
    "put_suggestion",
    "run_suggest",
    "main",
]
