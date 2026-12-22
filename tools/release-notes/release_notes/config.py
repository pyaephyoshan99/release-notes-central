"""Settings: environment variables, the .env file, and the run's Config."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from .environments import Environment, find_environment, parse_environments
from .errors import ReleaseNotesError


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines from a .env file without overriding real environment values."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def setting(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def require(name: str) -> str:
    value = setting(name)
    if not value:
        raise ReleaseNotesError(
            f"Missing setting {name}. Add it to the CI secrets/variables or to .env "
            "(see .env.example)."
        )
    return value


def flag(name: str, default: bool = False) -> bool:
    value = setting(name)
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def parse_projects(raw: str) -> list[tuple[str, str]]:
    """'Sprints=1201,Support Centres=1202' -> [('Sprints', '1201'), ('Support Centres', '1202')]."""
    projects = []
    for part in raw.split(","):
        if not part.strip():
            continue
        if "=" not in part:
            raise ReleaseNotesError(
                f"ASANA_PROJECTS entry '{part.strip()}' must look like 'Display name=project_id'."
            )
        name, gid = part.split("=", 1)
        projects.append((name.strip(), gid.strip()))
    return projects


Log = Callable[[str], None]


@dataclass(frozen=True)
class Config:
    deploy_env: str
    repository: str
    deployed_sha: str
    previous_sha: str
    marker_tag: str
    projects: list[tuple[str, str]]
    released_section: str
    posted_tag: str
    move_tasks: bool
    channel: str
    alert_channel: str
    include_other_changes: bool
    timezone: str
    mode: str = "deploy"
    ai_min_confidence: str = "high"
    alert_unmatched: bool = True
    announce_partial: bool = True
    partial_tag: str = "partly-live"
    # RELEASE_NOTES_ENVIRONMENTS, and for a deploy to a stage before the final one (such as
    # stg): its name and message heading. Empty stage: the final release (production).
    environments: tuple[Environment, ...] = ()
    stage: str = ""
    label: str = ""

    @classmethod
    def from_env(cls) -> Config:
        cfg = cls(
            deploy_env=setting("DEPLOY_ENV"),
            repository=setting("GITHUB_REPOSITORY"),
            deployed_sha=setting("DEPLOYED_SHA") or setting("GITHUB_SHA"),
            previous_sha=setting("PREVIOUS_SHA"),
            marker_tag=setting("MARKER_TAG", "prod-deployed"),
            projects=parse_projects(setting("ASANA_PROJECTS")),
            released_section=setting("RELEASED_SECTION_NAME", "Released - Prd Deployed"),
            posted_tag=setting("POSTED_TAG_NAME", "release-noted"),
            move_tasks=flag("MOVE_TASKS"),
            channel=setting("RELEASE_NOTES_CHANNEL"),
            alert_channel=setting("RELEASE_NOTES_ALERT_CHANNEL"),
            include_other_changes=flag("INCLUDE_OTHER_CHANGES"),
            timezone=setting("TIMEZONE", "Asia/Bangkok"),
            mode=release_notes_mode(),
            ai_min_confidence=ai_min_confidence(),
            alert_unmatched=flag("ALERT_UNMATCHED", default=True),
            announce_partial=flag("ANNOUNCE_PARTIAL", default=True),
            partial_tag=setting("PARTIAL_TAG_NAME", "partly-live"),
            environments=parse_environments(setting("RELEASE_NOTES_ENVIRONMENTS")),
        )
        # The final environment's own settings are the defaults for everything else too: the
        # digest, the PR suggestion, and which tasks count as released.
        final = next((e for e in cfg.environments if e.final), None)
        return cfg._with(final) if final else cfg

    def _with(self, env: Environment) -> Config:
        return replace(
            self,
            released_section=env.section or self.released_section,
            channel=env.channel or self.channel,
            posted_tag=env.tag or self.posted_tag,
            marker_tag=env.marker or self.marker_tag,
        )

    def for_deploy(self) -> Config:
        """The settings for the environment this deploy went to, from
        RELEASE_NOTES_ENVIRONMENTS. A stage before the final one (such as stg) posts its
        finished tasks headed "On <name>", moves them to its own section and tags them with
        its own tag (so the final deploy announces them again), from its own git tag. It sends
        no "no task" alerts (the final deploy does), and digest mode does not apply to it.

        Without the list, or for an environment not in it, the settings stay as they are
        (and skip_reason says whether the deploy is announced)."""
        env = find_environment(self.environments, self.deploy_env)
        if env is None:
            return self
        if env.final:
            return replace(self._with(env), deploy_env="production")
        return replace(
            self,
            stage=env.name,
            label=env.label or f"On {env.name}",
            released_section=env.section,
            channel=env.channel or self.channel,
            posted_tag=env.tag or f"{env.name}-noted",
            marker_tag=env.marker or f"{env.name}-deployed",
            alert_unmatched=False,
            mode="deploy",
        )


def ai_min_confidence() -> str:
    """The lowest AI confidence that links a PR to a task: high (default), medium or low."""
    level = setting("AI_MIN_CONFIDENCE", "high").lower()
    if level not in ("high", "medium", "low"):
        raise ReleaseNotesError(f"AI_MIN_CONFIDENCE must be high, medium or low, not '{level}'.")
    return level


def release_notes_mode() -> str:
    """deploy (post on every production deploy) or digest (post on a schedule)."""
    mode = setting("RELEASE_NOTES_MODE", "deploy").lower()
    if mode not in ("deploy", "digest"):
        raise ReleaseNotesError(
            f"RELEASE_NOTES_MODE must be 'deploy' or 'digest', not '{mode}'."
        )
    return mode


def skip_reason(cfg: Config) -> str | None:
    """Why this deploy posts nothing because of its environment, or None when it is announced:
    production, or an environment of RELEASE_NOTES_ENVIRONMENTS (after Config.for_deploy)."""
    if cfg.deploy_env.lower() == "production" or cfg.stage:
        return None
    if cfg.environments:
        names = ", ".join(n for e in cfg.environments for n in e.names)
        return (f"Skipping: '{cfg.deploy_env or 'unset'}' is not in RELEASE_NOTES_ENVIRONMENTS "
                f"({names}).")
    return f"Skipping: release notes run only for production (DEPLOY_ENV={cfg.deploy_env or 'unset'})."
