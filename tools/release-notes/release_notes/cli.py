"""Command line: python -m release_notes [--dry-run | --init | --digest | --suggest PR]."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .ai.matcher import AI_MODEL, ClaudeMatcher
from .clients.asana import Asana
from .clients.github import GitHub
from .clients.slack import Slack, send_alert
from .config import Config, flag, load_env_file, require, setting, skip_reason
from .deploy import run_deploy, run_init
from .digest import run_digest, run_digest_init
from .errors import ReleaseNotesError
from .suggest import run_suggest


def make_matcher():
    """A Claude matcher, or None when AI matching is off."""
    if setting("ANTHROPIC_API_KEY") and flag("AI_MATCHING", default=True):
        return ClaudeMatcher(setting("ANTHROPIC_API_KEY"), setting("AI_MODEL", AI_MODEL))
    return None


def suggest(cfg: Config, number: int, dry_run: bool) -> int:
    """--suggest: never fails the PR's checks or alerts Slack; problems are only warnings."""
    if not setting("ASANA_TOKEN") or make_matcher() is None:
        print("Skipping: needs ASANA_TOKEN and ANTHROPIC_API_KEY (a PR from a fork has no secrets).")
        return 0
    try:
        github = GitHub(require("GITHUB_TOKEN"), require("GITHUB_REPOSITORY"))
        return run_suggest(cfg, github, Asana(require("ASANA_TOKEN")), make_matcher(), number,
                           flag("PR_TITLE_CHANGED"), datetime.now().astimezone(), dry_run,
                           action=setting("PR_ACTION"))
    except ReleaseNotesError as e:
        print(f"::warning::Could not suggest an Asana task: {e}")
        return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Post release notes after a production deploy.")
    ap.add_argument("--dry-run", action="store_true", help="print what would happen; change nothing")
    ap.add_argument("--init", action="store_true",
                    help="set the prod-deployed tag; with --digest, mark waiting tasks as posted. Posts nothing")
    ap.add_argument("--digest", action="store_true",
                    help="post every task waiting in the released sections (run on a schedule)")
    ap.add_argument("--suggest", type=int, metavar="PR",
                    help="write the AI's suggested Asana task into this open PR's description")
    ap.add_argument("--init-if-new", action="store_true",
                    help="as --init when the environment's git tag does not exist yet (its first "
                         "deploy with the bot); otherwise a normal run")
    ap.add_argument("--env-file", default=".env", help="local settings file (default: .env)")
    args = ap.parse_args(argv)

    load_env_file(Path(args.env_file))
    slack: Slack | None = None
    cfg: Config | None = None
    try:
        cfg = Config.from_env()
        if setting("SLACK_BOT_TOKEN"):
            slack = Slack(setting("SLACK_BOT_TOKEN"))
        if args.suggest:
            return suggest(cfg, args.suggest, args.dry_run)
        if args.digest:
            asana = Asana(require("ASANA_TOKEN"))
            if args.init:
                return run_digest_init(cfg, asana, args.dry_run)
            return run_digest(cfg, asana, slack, datetime.now().astimezone(), args.dry_run)
        # The settings of the environment deployed to (RELEASE_NOTES_ENVIRONMENTS), if listed.
        cfg = cfg.for_deploy()
        # --init too: setting the production marker from a staging run would skip production work.
        reason = skip_reason(cfg)
        if reason:
            # Before any token is required, so dev and staging need no settings at all.
            print(reason)
            return 0
        github = GitHub(require("GITHUB_TOKEN"), require("GITHUB_REPOSITORY"))
        if args.init:
            return run_init(cfg, github, args.dry_run)
        if args.init_if_new and not args.dry_run and not cfg.previous_sha \
                and github.tag_sha(cfg.marker_tag) is None:
            # The first deploy to this environment with the bot: remember it, post nothing.
            return run_init(cfg, github, args.dry_run)
        asana = Asana(require("ASANA_TOKEN"))
        return run_deploy(
            cfg, github, asana, slack, datetime.now().astimezone(), args.dry_run, matcher=make_matcher()
        )
    except ReleaseNotesError as e:
        print(f"Release notes failed: {e}", file=sys.stderr)
        if args.digest:
            where = "the release notes digest"
        else:
            where = f"{cfg.repository} {cfg.deployed_sha[:7]}" if cfg else "unknown deploy"
        if not args.dry_run:
            send_alert(slack, cfg.alert_channel if cfg else "", f"Release notes failed for {where}: {e}")
        return 1
