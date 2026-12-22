"""RELEASE_NOTES_ENVIRONMENTS: one variable lists the environments, such as stg and prd.

A deploy to stg (a stage before the final one) posts its finished tasks headed "On stg",
moves them to its section ("Validation - UAT Stag") and tags them stg-noted, from its own git
tag. The deploy to prd (final) then announces the same tasks and moves them to Released."""

from dataclasses import replace

import pytest

from fakes import SPRINTS, SUPPORT, FakeAsana, FakeGitHub, FakeSlack, link, pr, task
from release_notes import Config, ReleaseNotesError, main
from release_notes.ai.linking import LIVE_PART_COMMENT
from release_notes.environments import find_environment, parse_environments
from test_pr_confirmation import PART_TICKED
from test_release_notes import CFG, T1, T2, deploy, two_prs

LIST = """
prd, production: final
stg, staging: section=Validation - UAT Stag; channel=C_STG
"""
BASE = replace(CFG, environments=parse_environments(LIST))
SECTIONS = {
    (SPRINTS, "released - prd deployed"): "sec-sprints-released",
    (SUPPORT, "released - prd deployed"): "sec-support-released",
    (SPRINTS, "validation - uat stag"): "sec-sprints-uat",
    (SUPPORT, "validation - uat stag"): "sec-support-uat",
}


def to(env: str) -> Config:
    return replace(BASE, deploy_env=env).for_deploy()


def with_stg_tag(github: FakeGitHub) -> FakeGitHub:
    github.tags["stg-deployed"] = "old"
    return github


# ---------------------------------------------------------------- reading the list

def test_the_list_gives_each_environment_its_settings() -> None:
    prd, stg = parse_environments(LIST)

    assert prd.final and prd.names == ("prd", "production")
    assert (stg.name, stg.section, stg.channel) == ("stg", "Validation - UAT Stag", "C_STG")
    assert find_environment((prd, stg), "STG") is stg
    assert find_environment((prd, stg), "production") is prd
    assert find_environment((prd, stg), "dev") is None


def test_a_stage_gets_default_tags_and_label_and_keeps_the_main_channel_if_none_is_set() -> None:
    envs = parse_environments("prd: final\nuat: section=UAT")
    cfg = replace(CFG, environments=envs, deploy_env="uat").for_deploy()

    assert (cfg.stage, cfg.label, cfg.posted_tag, cfg.marker_tag) == ("uat", "On uat", "uat-noted", "uat-deployed")
    assert (cfg.released_section, cfg.channel, cfg.alert_unmatched) == ("UAT", "C_NOTES", False)


def test_the_final_environment_keeps_the_usual_settings_unless_it_sets_its_own() -> None:
    prd = to("prd")
    assert (prd.deploy_env, prd.stage, prd.marker_tag, prd.posted_tag) == ("production", "", "prod-deployed", "release-noted")

    own = replace(CFG, environments=parse_environments(
        "prd: final; section=Done; channel=C_PRD; tag=shipped; marker=prd-deployed"), deploy_env="prd").for_deploy()
    assert (own.released_section, own.channel, own.posted_tag, own.marker_tag) == ("Done", "C_PRD", "shipped", "prd-deployed")


@pytest.mark.parametrize(("raw", "error"), [
    ("stg: section=UAT", "exactly one 'final'"),
    ("prd: final\nqa: final", "exactly one 'final'"),
    ("prd: final\nstg: channel=C1", "needs section="),
    ("prd: final\nstg: section=UAT; colour=red", "unknown setting 'colour=red'"),
    ("prd: final\nprd: section=X", "names 'prd' twice"),
    ("prd final", "must look like"),
])
def test_a_wrong_list_fails_with_a_clear_message(raw: str, error: str) -> None:
    with pytest.raises(ReleaseNotesError, match=error):
        parse_environments(raw)


def test_without_the_list_nothing_changes() -> None:
    assert parse_environments("") == ()
    assert replace(CFG, deploy_env="stg").for_deploy() == replace(CFG, deploy_env="stg")


# ---------------------------------------------------------------- deploys

def test_a_stg_deploy_posts_then_moves_the_tasks_to_its_section() -> None:
    github, asana, slack = with_stg_tag(two_prs()), FakeAsana(T1, T2, sections=SECTIONS), FakeSlack()

    code, _ = deploy(github, asana, slack, to("stg"))

    assert code == 0
    assert [channel for channel, _ in slack.posts] == ["C_STG"]
    assert slack.posts[0][1].startswith("*On stg 11 Dec* · not in production yet\n")
    assert asana.moves == [(T1.gid, "sec-sprints-uat"), (T2.gid, "sec-support-uat")]
    assert asana.tagged == [(T1.gid, "tag-stg-noted"), (T2.gid, "tag-stg-noted")]
    assert github.tags == {"prod-deployed": "old", "stg-deployed": "new"}


def test_the_prd_deploy_then_announces_them_again_and_moves_them_to_released() -> None:
    github, asana, slack = with_stg_tag(two_prs()), FakeAsana(T1, T2, sections=SECTIONS), FakeSlack()

    deploy(github, asana, slack, to("stg"))
    deploy(github, asana, slack, to("prd"))

    assert [channel for channel, _ in slack.posts] == ["C_STG", "C_NOTES"]
    assert slack.posts[1][1].startswith("*11 Dec*\n")
    assert asana.moves[2:] == [(T1.gid, "sec-sprints-released"), (T2.gid, "sec-support-released")]
    assert asana.tagged[2:] == [(T1.gid, "tag-release-noted"), (T2.gid, "tag-release-noted")]
    assert github.tags["prod-deployed"] == "new"


def test_an_environment_not_in_the_list_posts_nothing() -> None:
    github, asana, slack = two_prs(), FakeAsana(T1, T2, sections=SECTIONS), FakeSlack()

    code, log = deploy(github, asana, slack, to("dev"))

    assert code == 0 and "'dev' is not in RELEASE_NOTES_ENVIRONMENTS (prd, production, stg, staging)" in log
    assert slack.posts == [] and not asana.changed


def test_a_task_already_announced_on_stg_is_not_announced_there_twice() -> None:
    github = with_stg_tag(FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))]}))
    asana, slack = FakeAsana(replace(T1, tags=("stg-noted",)), sections=SECTIONS), FakeSlack()

    _, log = deploy(github, asana, slack, to("stg"))

    assert slack.posts == [] and not asana.changed
    assert "Already announced (stg-noted)" in log


def test_a_piece_on_stg_gets_its_own_comment_and_the_task_stays() -> None:
    t5 = task("1209000000000005", "Let members freeze their membership", (SPRINTS, "Sprints"))
    github = with_stg_tag(FakeGitHub(commits={
        "c1": [pr(3, title="Freeze form", body=f"{link(t5.gid)}\n{PART_TICKED}")],
    }))
    asana, slack = FakeAsana(t5, sections=SECTIONS), FakeSlack()

    deploy(github, asana, slack, to("stg"))

    assert "*Partly live*" in slack.posts[0][1]
    [(gid, text)] = asana.comments
    assert gid == t5.gid and text.startswith("Part of this task is on stg: pull request #3")
    assert "moves to 'Validation - UAT Stag' when a pull request that completes it is deployed to stg." in text
    assert LIVE_PART_COMMENT.match(text) is None  # prd does not count it as live
    assert not asana.changed


def test_a_stg_deploy_sends_no_alert_about_pull_requests_without_a_task() -> None:
    github = with_stg_tag(FakeGitHub(commits={"c1": [pr(7, title="Tidy the CSS")]}))
    asana, slack = FakeAsana(sections=SECTIONS), FakeSlack()

    deploy(github, asana, slack, to("stg"))

    assert slack.posts == [] and github.tags["stg-deployed"] == "new"


def test_a_missing_stage_section_is_reported_after_posting() -> None:
    github, asana, slack = with_stg_tag(two_prs()), FakeAsana(T1, T2), FakeSlack()

    with pytest.raises(ReleaseNotesError, match="no section 'Validation - UAT Stag'"):
        deploy(github, asana, slack, to("stg"))
    assert [channel for channel, _ in slack.posts] == ["C_STG"]


def test_a_stg_dry_run_shows_the_heading_and_changes_nothing() -> None:
    github, asana, slack = with_stg_tag(two_prs()), FakeAsana(T1, T2, sections=SECTIONS), FakeSlack()

    _, log = deploy(github, asana, slack, to("stg"), dry_run=True)

    assert "On stg 11 Dec · not in production yet" in log
    assert "would move them to 'Validation - UAT Stag' and tag them 'stg-noted'" in log
    assert slack.posts == [] and not asana.changed and github.tags["stg-deployed"] == "old"


# ---------------------------------------------------------------- from the settings

def settings(monkeypatch, env: str, raw: str = LIST, mode: str = "deploy") -> Config:
    monkeypatch.setenv("DEPLOY_ENV", env)
    monkeypatch.setenv("RELEASE_NOTES_ENVIRONMENTS", raw)
    monkeypatch.setenv("RELEASE_NOTES_MODE", mode)
    for name in ("MARKER_TAG", "POSTED_TAG_NAME", "RELEASED_SECTION_NAME"):
        monkeypatch.delenv(name, raising=False)
    return Config.from_env()


def test_digest_mode_does_not_apply_to_a_stage(monkeypatch) -> None:
    cfg = settings(monkeypatch, "stg", mode="digest").for_deploy()

    assert (cfg.stage, cfg.mode, cfg.released_section) == ("stg", "deploy", "Validation - UAT Stag")


def test_the_digest_and_suggestion_use_the_final_environments_settings(monkeypatch) -> None:
    cfg = settings(monkeypatch, "", "prd: final; section=Done; tag=shipped\nstg: section=UAT")

    assert (cfg.released_section, cfg.posted_tag) == ("Done", "shipped")


def test_a_wrong_list_fails_the_run_and_alerts(monkeypatch, capsys, tmp_path) -> None:
    for name in ("GITHUB_TOKEN", "ASANA_TOKEN", "SLACK_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEPLOY_ENV", "stg")
    monkeypatch.setenv("RELEASE_NOTES_ENVIRONMENTS", "stg: section=UAT")

    assert main(["--env-file", str(tmp_path / "none")]) == 1
    assert "exactly one 'final'" in capsys.readouterr().err


def test_an_unlisted_environment_needs_no_settings_at_all(monkeypatch, capsys, tmp_path) -> None:
    for name in ("GITHUB_TOKEN", "ASANA_TOKEN", "SLACK_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEPLOY_ENV", "dev")
    monkeypatch.setenv("RELEASE_NOTES_ENVIRONMENTS", LIST)

    assert main(["--env-file", str(tmp_path / "none")]) == 0
    assert "'dev' is not in RELEASE_NOTES_ENVIRONMENTS" in capsys.readouterr().out


# ---------------------------------------------------------------- the first deploy to an environment

def run_cli(monkeypatch, tmp_path, github: FakeGitHub, *args: str) -> int:
    import release_notes.cli as cli

    monkeypatch.setattr(cli, "GitHub", lambda token, repo: github)
    monkeypatch.setattr(cli, "Asana", lambda token: FakeAsana(T1, T2, sections=SECTIONS))
    for name, value in {"GITHUB_TOKEN": "t", "ASANA_TOKEN": "t", "GITHUB_REPOSITORY": "acme/app",
                        "DEPLOYED_SHA": "new", "RELEASE_NOTES_ENVIRONMENTS": LIST}.items():
        monkeypatch.setenv(name, value)
    for name in ("SLACK_BOT_TOKEN", "PREVIOUS_SHA", "ANTHROPIC_API_KEY", "MARKER_TAG"):
        monkeypatch.delenv(name, raising=False)
    return main(["--env-file", str(tmp_path / "none"), *args])


def test_the_first_deploy_to_an_environment_only_sets_its_tag(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setenv("DEPLOY_ENV", "stg")
    github = two_prs()  # has prod-deployed, not stg-deployed

    assert run_cli(monkeypatch, tmp_path, github, "--init-if-new") == 0
    assert github.tags == {"prod-deployed": "old", "stg-deployed": "new"}
    assert github.compared == []  # nothing was announced
    assert "The next stg deploy posts from here" in capsys.readouterr().out


def test_init_if_new_is_a_normal_run_once_the_tag_exists(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setenv("DEPLOY_ENV", "prd")
    github = two_prs()

    run_cli(monkeypatch, tmp_path, github, "--init-if-new", "--dry-run")

    assert github.compared == [("old", "new")]
    assert "DRY RUN: would post 2 task(s)" in capsys.readouterr().out
