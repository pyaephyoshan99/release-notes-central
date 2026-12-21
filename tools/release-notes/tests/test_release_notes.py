"""Event B: a production deploy posts the release notes, then updates Asana and the tag."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from release_notes import ReleaseNotesError
from fakes import SPRINTS, SUPPORT, FakeAsana, FakeGitHub, FakeSlack, link, pr, task
from release_notes import Config, main, run_deploy, run_init

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)  # 10:00 on 11 Dec in Bangkok.

CFG = Config(
    deploy_env="production",
    repository="acme/app",
    deployed_sha="new",
    previous_sha="",
    marker_tag="prod-deployed",
    projects=[("Sprints", SPRINTS), ("Support Centres", SUPPORT)],
    released_section="Released - Prd Deployed",
    posted_tag="release-noted",
    move_tasks=True,
    channel="C_NOTES",
    alert_channel="C_ALERTS",
    include_other_changes=False,
    timezone="Asia/Bangkok",
)

T1 = task("1209000000000001", "To copy from last cycle", (SPRINTS, "Sprints"))
T2 = task("1209000000000002", "CASE 10417: Change the error message", (SUPPORT, "Support Centres"))


def deploy(github, asana, slack, cfg=CFG, dry_run=False):
    lines: list[str] = []
    code = run_deploy(cfg, github, asana, slack, NOW, dry_run, log=lines.append)
    return code, "\n".join(lines)


def two_prs() -> FakeGitHub:
    return FakeGitHub(commits={
        "c1": [pr(1, body=link(T1.gid))],
        "c2": [pr(2, body=link(T2.gid))],
    })


def test_a_production_deploy_posts_moves_tags_and_marks() -> None:
    github, asana, slack = two_prs(), FakeAsana(T1, T2), FakeSlack()

    code, _ = deploy(github, asana, slack)

    assert code == 0
    assert slack.posts == [(
        "C_NOTES",
        "*11 Dec*\n\n*Sprints*\n1. <https://app.asana.com/0/0/1209000000000001|To copy from last cycle>"
        "\n\n*Support Centres*\n"
        "1. <https://app.asana.com/0/0/1209000000000002|CASE 10417: Change the error message>",
    )]
    assert asana.moves == [(T1.gid, "sec-sprints-released"), (T2.gid, "sec-support-released")]
    assert asana.tagged == [(T1.gid, "tag-release-noted"), (T2.gid, "tag-release-noted")]
    assert github.tags["prod-deployed"] == "new"


@pytest.mark.parametrize("env", ["staging", "dev", "", "Production-like"])
def test_not_production_posts_nothing(env: str) -> None:
    github, asana, slack = two_prs(), FakeAsana(T1, T2), FakeSlack()

    code, log = deploy(github, asana, slack, replace(CFG, deploy_env=env))

    assert code == 0
    assert log.startswith("Skipping")
    assert slack.posts == [] and not asana.changed and github.compared == []


def test_dev_and_staging_need_no_settings_at_all(monkeypatch, capsys, tmp_path) -> None:
    for name in ("GITHUB_TOKEN", "ASANA_TOKEN", "SLACK_BOT_TOKEN", "ASANA_PROJECTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEPLOY_ENV", "staging")

    assert main(["--env-file", str(tmp_path / "none")]) == 0
    assert "Skipping" in capsys.readouterr().out


def test_without_a_previous_marker_it_fails_and_posts_nothing() -> None:
    github, asana, slack = FakeGitHub(tag=None), FakeAsana(T1), FakeSlack()

    with pytest.raises(ReleaseNotesError, match="--init"):
        deploy(github, asana, slack)
    assert slack.posts == [] and github.tags == {}


def test_previous_sha_from_the_deploy_tool_wins_over_the_tag() -> None:
    github = two_prs()

    deploy(github, FakeAsana(T1, T2), FakeSlack(), replace(CFG, previous_sha="given"))

    assert github.compared == [("given", "new")]


@pytest.mark.parametrize(("status", "word"), [("behind", "rollback"), ("identical", "redeploy")])
def test_a_rollback_or_redeploy_posts_nothing(status: str, word: str) -> None:
    github = two_prs()
    github.status = status
    asana, slack = FakeAsana(T1, T2), FakeSlack()

    code, log = deploy(github, asana, slack)

    assert code == 0 and word in log
    assert slack.posts == [] and not asana.changed
    assert github.tags["prod-deployed"] == "old"


def test_a_pr_without_an_asana_link_is_logged_not_posted() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [pr(2, title="Bump deps")]})
    slack = FakeSlack()

    _, log = deploy(github, FakeAsana(T1), slack)

    assert "PR #2 has no Asana task: Bump deps" in log
    assert "Bump deps" not in slack.posts[0][1]


def test_other_changes_section_when_turned_on() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [pr(2, title="Bump deps")]})
    slack = FakeSlack()

    deploy(github, FakeAsana(T1), slack, replace(CFG, include_other_changes=True))

    assert "*Other changes*\n1. <https://github.com/acme/app/pull/2|#2 Bump deps>" in slack.posts[0][1]


def test_duplicate_prs_and_tasks_are_listed_once() -> None:
    same = pr(1, body=link(T1.gid))
    github = FakeGitHub(commits={
        "c1": [same], "c2": [same],               # Two commits of one PR.
        "c3": [pr(2, body=link(T1.gid))],         # Another PR for the same task.
    })
    slack = FakeSlack()

    deploy(github, FakeAsana(T1), slack)

    assert slack.posts[0][1].count("To copy from last cycle") == 1


def test_a_task_already_tagged_is_not_announced_again() -> None:
    tagged = replace(T1, tags=("release-noted",))
    slack = FakeSlack()

    _, log = deploy(two_prs(), FakeAsana(tagged, T2), slack)

    assert "Already announced (release-noted): To copy from last cycle" in log
    assert "To copy from last cycle" not in slack.posts[0][1]
    assert "CASE 10417" in slack.posts[0][1]


def test_nothing_new_posts_nothing_but_moves_the_marker() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, title="Bump deps")]})
    slack = FakeSlack()

    code, log = deploy(github, FakeAsana(), slack)

    assert code == 0 and "No new tasks" in log
    assert [c for c, _ in slack.posts] == ["C_ALERTS"]  # only the unmatched-PR alert
    assert github.tags["prod-deployed"] == "new"


def test_slack_failure_changes_nothing_so_the_next_deploy_retries() -> None:
    github, asana = two_prs(), FakeAsana(T1, T2)

    with pytest.raises(ReleaseNotesError, match="not_in_channel.*next production deploy"):
        deploy(github, asana, FakeSlack(fail="not_in_channel"))
    assert not asana.changed
    assert github.tags["prod-deployed"] == "old"


def test_dry_run_prints_the_notes_and_changes_nothing() -> None:
    github, asana, slack = two_prs(), FakeAsana(T1, T2), FakeSlack()

    code, log = deploy(github, asana, slack, dry_run=True)

    assert code == 0
    assert "DRY RUN: would post 2 task(s) to C_NOTES" in log
    assert "11 Dec\n\nSprints\n1. To copy from last cycle" in log
    assert slack.posts == [] and not asana.changed
    assert github.tags["prod-deployed"] == "old"


def test_move_tasks_off_posts_but_leaves_asana_alone() -> None:
    github, asana, slack = two_prs(), FakeAsana(T1, T2), FakeSlack()

    _, log = deploy(github, asana, slack, replace(CFG, move_tasks=False))

    assert len(slack.posts) == 1
    assert not asana.changed and "Asana was not changed" in log
    assert github.tags["prod-deployed"] == "new"


def test_an_asana_failure_after_posting_still_moves_the_marker_and_reports() -> None:
    github, asana = two_prs(), FakeAsana(T1, T2)
    asana.fail_tagging = True

    with pytest.raises(ReleaseNotesError, match="may be posted again"):
        deploy(github, asana, FakeSlack())
    assert github.tags["prod-deployed"] == "new"


def test_a_missing_released_section_is_reported() -> None:
    asana = FakeAsana(T1, sections={})

    with pytest.raises(ReleaseNotesError, match="no section 'Released - Prd Deployed'"):
        deploy(FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))]}), asana, FakeSlack())
    assert asana.tagged == [(T1.gid, "tag-release-noted")]


def test_an_unreadable_task_is_skipped() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link("1209000000000404"))]})

    code, log = deploy(github, FakeAsana(), FakeSlack())

    assert code == 0 and "1209000000000404 could not be read" in log


def test_init_sets_the_marker_without_posting() -> None:
    github, lines = FakeGitHub(tag=None), []

    run_init(CFG, github, dry_run=False, log=lines.append)

    assert github.tags == {"prod-deployed": "new"}


def test_init_dry_run_changes_nothing() -> None:
    github, lines = FakeGitHub(tag=None), []

    run_init(CFG, github, dry_run=True, log=lines.append)

    assert github.tags == {} and "would set tag prod-deployed" in lines[0]


def test_init_on_staging_does_not_touch_the_production_marker(monkeypatch, capsys, tmp_path) -> None:
    for name in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "DEPLOYED_SHA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEPLOY_ENV", "staging")

    # No GitHub token is even needed: it stops before talking to GitHub.
    assert main(["--init", "--env-file", str(tmp_path / "none")]) == 0
    assert "only for production" in capsys.readouterr().out


def test_move_tasks_off_writes_nothing_to_asana() -> None:
    T5 = task("1209000000000005", "Sound picker", (SPRINTS, "Sprints"))
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [pr(3, body=f"{link(T5.gid)} (part)")]})
    asana, slack = FakeAsana(T1, T5), FakeSlack()

    _, log = deploy(github, asana, slack, replace(CFG, move_tasks=False))

    assert not asana.changed and asana.comments == []
    assert len(slack.posts) == 1 and "MOVE_TASKS is off" in log


def test_digest_mode_with_move_tasks_off_stops_before_changing_anything() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))]})
    asana = FakeAsana(T1)

    with pytest.raises(ReleaseNotesError, match="Digest mode needs MOVE_TASKS=true"):
        deploy(github, asana, FakeSlack(), replace(CFG, mode="digest", move_tasks=False))
    assert not asana.changed and github.tags["prod-deployed"] == "old"
