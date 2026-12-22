"""RELEASE_NOTES_ENVIRONMENTS: the environments a deploy can announce, one per line.

    prd, production: final
    stg, staging: section=Validation - UAT Stag; channel=C0STG

Each line: the environment's names (as the deploy passes them, any case), a colon, then
settings separated by ";". The deploy names its environment (the workflow's `environment`
input); the line with that name decides what the deploy does.

- `final`: the real release (exactly one line). It uses the usual settings unless the line
  sets them: RELEASED_SECTION_NAME, RELEASE_NOTES_CHANNEL, POSTED_TAG_NAME, MARKER_TAG.
  Only it sends "no task" alerts, and the digest and the PR suggestion use its settings.
- Any other line is a stage before it, such as staging. Its deploy posts its finished tasks
  headed "On <name>", moves them to its `section` (required) and tags them with its `tag`,
  so the final deploy announces and moves them again.

Settings: section, channel, tag (the Asana tag for "announced here"; default <name>-noted),
marker (the git tag of the last deploy announced; default <name>-deployed), label (the
heading; default "On <name>").
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import ReleaseNotesError

KEYS = ("section", "channel", "tag", "marker", "label")


@dataclass(frozen=True)
class Environment:
    names: tuple[str, ...]  # the first is used in messages and default tag names
    final: bool = False
    section: str = ""
    channel: str = ""
    tag: str = ""
    marker: str = ""
    label: str = ""

    @property
    def name(self) -> str:
        return self.names[0]

    def matches(self, deploy_env: str) -> bool:
        return deploy_env.strip().lower() in (n.lower() for n in self.names)


def parse_environments(raw: str) -> tuple[Environment, ...]:
    """Read RELEASE_NOTES_ENVIRONMENTS. Empty: no list (production only, as before)."""
    envs: list[Environment] = []
    for number, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        where = f"RELEASE_NOTES_ENVIRONMENTS line {number}"
        names_part, colon, rest = line.partition(":")
        names = tuple(n.strip() for n in names_part.split(",") if n.strip())
        if not colon or not names:
            raise ReleaseNotesError(f"{where} must look like 'stg: section=...', not '{line}'.")
        final = False
        values: dict[str, str] = {}
        for item in (i.strip() for i in rest.split(";")):
            if not item:
                continue
            if item.lower() == "final":
                final = True
                continue
            key, eq, value = (p.strip() for p in item.partition("="))
            key = key.lower()
            if not eq or key not in KEYS:
                raise ReleaseNotesError(
                    f"{where}: unknown setting '{item}'. Use final, or "
                    + ", ".join(f"{k}=..." for k in KEYS) + "."
                )
            values[key] = value
        envs.append(Environment(names=names, final=final, **values))
    return _checked(tuple(envs))


def _checked(envs: tuple[Environment, ...]) -> tuple[Environment, ...]:
    if not envs:
        return envs
    finals = [e for e in envs if e.final]
    if len(finals) != 1:
        raise ReleaseNotesError(
            "RELEASE_NOTES_ENVIRONMENTS needs exactly one 'final' environment (the real "
            f"release, such as prd), not {len(finals)}."
        )
    seen: set[str] = set()
    for e in envs:
        for n in e.names:
            if n.lower() in seen:
                raise ReleaseNotesError(f"RELEASE_NOTES_ENVIRONMENTS names '{n}' twice.")
            seen.add(n.lower())
        if not e.final and not e.section:
            raise ReleaseNotesError(
                f"RELEASE_NOTES_ENVIRONMENTS: '{e.name}' needs section=<the Asana section its "
                "deploys move tasks to>, such as section=Validation - UAT Stag."
            )
    return envs


def find_environment(envs: tuple[Environment, ...], deploy_env: str) -> Environment | None:
    """The environment a deploy went to. "production" (the workflow's name for the
    repository's production environment) also means the final one."""
    for e in envs:
        if e.matches(deploy_env):
            return e
    if deploy_env.strip().lower() == "production":
        return next((e for e in envs if e.final), None)
    return None
