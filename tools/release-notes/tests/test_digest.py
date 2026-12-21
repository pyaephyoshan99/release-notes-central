"""Digest mode: deploys only move tasks in Asana; a scheduled digest posts them all at once."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from fakes import SPRINTS, SUPPORT, FakeAsana, FakeGitHub, FakeSlack, link, pr, task
from release_notes import ReleaseNotesError, main, run_deploy, run_digest, run_digest_init
from test_release_notes import CFG, T1, T2

DIGEST = replace(CFG, mode="digest")
THURSDAY = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)  # 21:00 on Thursday 17 Dec in Bangkok.
T3 = task("1209000000000003", "CASE 10520: Course page is missing", (SUPPORT, "Support Centres"))
OLD = task("1209000000000009", "Released last month", (SPRINTS, "Sprints"))


def deploy(github, asana, slack, dry_run=False):
    lines: list[str] = []
    code = run_deploy(DIGEST, github, asana, slack, THURSDAY, dry_run, log=lines.append)
    return code, "\n".join(lines)


def digest(asana, slack, cfg=DIGEST, dry_run=False):
    lines: list[str] = []
    code = run_digest(cfg, asana, slack, THURSDAY, dry_run, log=lines.append)
    return code, "\n".join(lines)


def repo(*task_gids: str) -> FakeGitHub:
    return FakeGitHub(commits={f"c{i}": [pr(i, body=link(g))] for i, g in enumerate(task_gids, 1)})


def test_a_deploy_in_digest_mode_moves_the_tasks_but_posts_and_tags_nothing() -> None:
    github, asana, slack = repo(T1.gid, T2.gid), FakeAsana(T1, T2), FakeSlack()

    code, out = deploy(github, asana, slack)

    assert code == 0
    assert slack.posts == []
    assert asana.moves == [(T1.gid, "sec-sprints-released"), (T2.gid, "sec-support-released")]
    assert asana.tagged == []
    assert github.tags["prod-deployed"] == "new"
    assert "The next digest posts them" in out


def test_two_repos_deploying_then_one_digest_gives_one_message_with_everything() -> None:
    asana, slack = FakeAsana(T1, T2, T3), FakeSlack()
    deploy(repo(T1.gid, T2.gid), asana, slack)   # the backend deploys on Monday
    deploy(repo(T3.gid), asana, slack)           # the frontend deploys on Wednesday

    code, _ = digest(asana, slack)

    assert code == 0
    assert slack.posts == [(
        "C_NOTES",
        "*17 Dec*\n\n*Sprints*\n1. <https://app.asana.com/0/0/1209000000000001|To copy from last cycle>"
        "\n\n*Support Centres*\n"
        "1. <https://app.asana.com/0/0/1209000000000002|CASE 10417: Change the error message>\n"
        "2. <https://app.asana.com/0/0/1209000000000003|CASE 10520: Course page is missing>",
    )]
    assert sorted(g for g, _ in asana.tagged) == sorted([T1.gid, T2.gid, T3.gid])


def test_the_next_digest_posts_only_what_was_released_since() -> None:
    asana, slack = FakeAsana(T1, T2, T3), FakeSlack()
    deploy(repo(T1.gid), asana, slack)
    digest(asana, slack)
    deploy(repo(T3.gid), asana, slack)

    digest(asana, slack)

    assert len(slack.posts) == 2
    assert "Course page is missing" in slack.posts[1][1]
    assert "To copy from last cycle" not in slack.posts[1][1]


def test_a_digest_with_nothing_waiting_posts_nothing() -> None:
    asana, slack = FakeAsana(T1), FakeSlack()

    code, out = digest(asana, slack)

    assert code == 0
    assert slack.posts == []
    assert "Nothing new to post" in out


def test_a_failed_slack_post_tags_nothing_so_the_next_digest_posts_them() -> None:
    asana = FakeAsana(T1)
    deploy(repo(T1.gid), asana, FakeSlack())

    with pytest.raises(ReleaseNotesError, match="next digest will post these tasks"):
        digest(asana, FakeSlack(fail="not_in_channel"))
    assert asana.tagged == []

    slack = FakeSlack()
    digest(asana, slack)
    assert len(slack.posts) == 1


def test_a_dry_run_digest_prints_and_changes_nothing() -> None:
    asana, slack = FakeAsana(T1), FakeSlack()
    deploy(repo(T1.gid), asana, slack)

    code, out = digest(asana, slack, dry_run=True)

    assert code == 0
    assert slack.posts == [] and asana.tagged == []
    assert "DRY RUN: would post 1 task(s)" in out and "To copy from last cycle" in out


def test_digest_init_marks_tasks_already_released_without_posting_them() -> None:
    asana, slack = FakeAsana(OLD, T1), FakeSlack()
    asana.move_to_section(OLD.gid, "sec-sprints-released")   # moved by hand, long ago

    run_digest_init(DIGEST, asana, dry_run=False, log=lambda _: None)
    deploy(repo(T1.gid), asana, slack)
    digest(asana, slack)

    assert slack.posts and "Released last month" not in slack.posts[0][1]
    assert "To copy from last cycle" in slack.posts[0][1]


def test_a_task_moved_to_released_by_hand_is_posted_too() -> None:
    asana, slack = FakeAsana(T1), FakeSlack()
    asana.move_to_section(T1.gid, "sec-sprints-released")

    digest(asana, slack)

    assert "To copy from last cycle" in slack.posts[0][1]


def test_a_deploy_that_cannot_move_a_task_keeps_the_marker_so_the_next_deploy_retries() -> None:
    github = repo(T1.gid)
    asana = FakeAsana(T1, sections={})   # no Released section

    with pytest.raises(ReleaseNotesError, match="next deploy tries again"):
        deploy(github, asana, FakeSlack())
    assert github.tags["prod-deployed"] == "old"


def test_a_project_without_a_released_section_is_reported_but_the_others_are_posted() -> None:
    asana, slack = FakeAsana(T1), FakeSlack()
    asana.sections.pop((SUPPORT, "released - prd deployed"))
    asana.move_to_section(T1.gid, "sec-sprints-released")

    with pytest.raises(ReleaseNotesError, match="Support Centres: no section"):
        digest(asana, slack)
    assert "To copy from last cycle" in slack.posts[0][1]


def test_an_unknown_mode_is_refused(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setenv("RELEASE_NOTES_MODE", "weekly")

    code = main(["--digest", "--env-file", str(tmp_path / "none.env")])

    assert code == 1
    assert "must be 'deploy' or 'digest'" in capsys.readouterr().err
