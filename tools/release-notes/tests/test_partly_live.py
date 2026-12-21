"""Pieces of a task (e.g. the frontend before the backend) are announced as "Partly live"."""

from dataclasses import replace

import pytest

from fakes import FakeAsana, FakeGitHub, FakeSlack, link, pr
from release_notes import ReleaseNotesError, run_deploy, run_digest
from test_digest import DIGEST, THURSDAY, digest
from test_pr_confirmation import PART_TICKED, T5, alerts, notes
from test_release_notes import CFG, NOW, T1

FRONTEND = pr(3, title="Add theme picker", body=f"{link(T5.gid)}\n{PART_TICKED}")
BACKEND = pr(4, title="Add theme API", body=link(T5.gid))


def deploy(github, asana, slack, cfg=CFG, dry_run=False):
    lines: list[str] = []
    code = run_deploy(cfg, github, asana, slack, NOW, dry_run, log=lines.append)
    return code, "\n".join(lines)


# ---------------------------------------------------------------- deploy mode


def test_a_deployed_piece_is_listed_as_partly_live_and_the_task_stays() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [FRONTEND]}), FakeAsana(T5), FakeSlack()

    code, out = deploy(github, asana, slack)

    assert code == 0 and asana.moves == [] and asana.tagged == []
    (note,) = notes(slack)
    assert "*Partly live* (more of the task is still to come)" in note
    assert f"1. <{T5.url}|{T5.name}>: <{FRONTEND.url}|#3 Add theme picker>" in note
    assert "and 1 partly live" in out
    assert github.tags["prod-deployed"] == "new"


def test_finished_and_partly_live_tasks_share_one_message() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [FRONTEND]})
    asana, slack = FakeAsana(T1, T5), FakeSlack()

    deploy(github, asana, slack)

    (note,) = notes(slack)
    assert note.index(T1.name) < note.index("*Partly live*") < note.index(T5.name)
    assert [gid for gid, _ in asana.moves] == [T1.gid]


def test_the_last_piece_announces_the_task_as_released_not_partly_live() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [FRONTEND], "c2": [BACKEND]}), FakeAsana(T5), FakeSlack()

    deploy(github, asana, slack)

    (note,) = notes(slack)
    assert T5.name in note and "Partly live" not in note
    assert asana.moves == [(T5.gid, "sec-sprints-released")]


def test_announce_partial_off_posts_nothing_for_a_piece() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [FRONTEND]}), FakeAsana(T5), FakeSlack()

    _, out = deploy(github, asana, slack, cfg=replace(CFG, announce_partial=False))

    assert slack.posts == [] and "No new tasks to announce" in out
    assert len(asana.comments) == 1  # the task still gets its "part is live" comment


def test_a_dry_run_shows_the_partly_live_group_and_changes_nothing() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [FRONTEND]}), FakeAsana(T5), FakeSlack()

    _, out = deploy(github, asana, slack, dry_run=True)

    assert "Partly live" in out and f"{T5.name}: #3 Add theme picker" in out
    assert slack.posts == [] and asana.comments == [] and github.tags["prod-deployed"] == "old"


def test_a_failed_post_changes_nothing() -> None:
    github, asana = FakeGitHub(commits={"c1": [FRONTEND]}), FakeAsana(T5)
    slack = FakeSlack(fail="channel_not_found")

    try:
        deploy(github, asana, slack)
    except Exception as e:
        assert "Nothing was changed" in str(e)
    assert asana.comments == [] and github.tags["prod-deployed"] == "old"


# ---------------------------------------------------------------- digest mode


def deploy_digest(github, asana):
    lines: list[str] = []
    run_deploy(DIGEST, github, asana, FakeSlack(), THURSDAY, False, log=lines.append)
    return "\n".join(lines)


def test_in_digest_mode_a_piece_is_tagged_and_the_digest_lists_it_once() -> None:
    asana, slack = FakeAsana(T5), FakeSlack()

    out = deploy_digest(FakeGitHub(commits={"c1": [FRONTEND]}), asana)
    assert "partly-live" in asana.tasks[T5.gid].tags and asana.moves == []
    assert "next digest lists them as partly live" in out

    digest(asana, slack)
    (note,) = notes(slack)
    assert "*Partly live*" in note and f"<{FRONTEND.url}|#3 Add theme picker>" in note
    assert "partly-live" not in asana.tasks[T5.gid].tags
    assert "release-noted" not in asana.tasks[T5.gid].tags  # not finished, so not posted

    _, out = digest(asana, slack)  # nothing new since
    assert len(notes(slack)) == 1 and "Nothing new to post" in out


def test_the_digest_lists_a_finished_task_as_released_and_drops_its_partly_live_tag() -> None:
    asana, slack = FakeAsana(T5), FakeSlack()
    deploy_digest(FakeGitHub(commits={"c1": [FRONTEND]}), asana)
    deploy_digest(FakeGitHub(tag="new", commits={"c2": [BACKEND]}), asana)

    digest(asana, slack)

    (note,) = notes(slack)
    assert T5.name in note and "Partly live" not in note
    assert "partly-live" not in asana.tasks[T5.gid].tags and "release-noted" in asana.tasks[T5.gid].tags


def test_a_dry_run_digest_keeps_the_partly_live_tag() -> None:
    asana, slack = FakeAsana(T5), FakeSlack()
    deploy_digest(FakeGitHub(commits={"c1": [FRONTEND]}), asana)

    _, out = digest(asana, slack, dry_run=True)

    assert "Partly live" in out and slack.posts == []
    assert "partly-live" in asana.tasks[T5.gid].tags


def test_the_digest_ignores_partly_live_tags_when_turned_off() -> None:
    asana, slack = FakeAsana(T5), FakeSlack()
    deploy_digest(FakeGitHub(commits={"c1": [FRONTEND]}), asana)

    _, out = digest(asana, slack, cfg=replace(DIGEST, announce_partial=False))

    assert slack.posts == [] and "partly-live" in asana.tasks[T5.gid].tags
    assert alerts(slack) == []


def test_in_digest_mode_the_comment_is_written_before_the_tag() -> None:
    class OrderedAsana(FakeAsana):
        def add_tag(self, task_gid, tag_gid):
            if tag_gid == "tag-partly-live":
                assert any(gid == task_gid for gid, _ in self.comments), "tag before comment"
            super().add_tag(task_gid, tag_gid)

    asana = OrderedAsana(T5)
    deploy_digest(FakeGitHub(commits={"c1": [FRONTEND]}), asana)
    assert "partly-live" in asana.tasks[T5.gid].tags


def test_in_digest_mode_a_failed_comment_stops_before_the_marker_moves() -> None:
    github, asana = FakeGitHub(commits={"c1": [FRONTEND]}), FakeAsana(T5)
    asana.fail_comments = True

    with pytest.raises(ReleaseNotesError, match="Could not record the partly live pieces"):
        run_deploy(DIGEST, github, asana, FakeSlack(), THURSDAY, False, log=lambda _: None)
    assert github.tags["prod-deployed"] == "old" and "partly-live" not in asana.tasks[T5.gid].tags


def test_the_digest_keeps_a_partly_live_tag_whose_comment_is_missing() -> None:
    asana, slack = FakeAsana(replace(T5, tags=("partly-live",))), FakeSlack()

    _, out = digest(asana, slack)

    assert slack.posts == [] and "partly-live" in asana.tasks[T5.gid].tags
    assert "stays tagged for the next digest" in out
