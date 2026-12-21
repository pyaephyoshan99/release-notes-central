"""Long release notes are split into several Slack messages, between tasks, and each
message's tasks are updated in Asana right after it is posted."""

from dataclasses import replace

import pytest

import release_notes.formatting
from fakes import SPRINTS, FakeAsana, FakeGitHub, FakeSlack, link, pr, task
from release_notes import ReleaseNotesError, split_notes
from test_digest import DIGEST, digest
from test_release_notes import CFG, NOW, deploy

TASKS = [task(f"12090000000001{i:02d}", f"Task number {i} with a fairly long name to fill space",
              (SPRINTS, "Sprints")) for i in range(30)]


def many(n=30):
    github = FakeGitHub(commits={f"c{i}": [pr(i + 1, body=link(t.gid))] for i, t in enumerate(TASKS[:n])})
    return github, FakeAsana(*TASKS[:n])


def notes(slack):
    return [t for _, t in slack.posts if not t.startswith(":warning:")]


def test_split_keeps_every_task_in_order_and_each_message_under_the_limit() -> None:
    groups = [("Sprints", TASKS)]
    batches = split_notes(groups, [], [], NOW, limit=1500)

    assert len(batches) > 1
    assert [t.gid for b in batches for t in b.tasks] == [t.gid for t in TASKS]
    assert all(len(b.text(NOW, " (9/9)")) <= 1500 for b in batches)


def test_a_short_message_is_not_split() -> None:
    assert len(split_notes([("Sprints", TASKS[:3])], [], [], NOW)) == 1


def test_a_long_deploy_message_is_sent_in_numbered_parts(monkeypatch) -> None:
    monkeypatch.setattr(release_notes.formatting, "MAX_MESSAGE_CHARS", 1500)
    github, asana = many()
    slack = FakeSlack()

    _, log = deploy(github, asana, slack)

    posts = notes(slack)
    assert len(posts) > 1 and posts[0].startswith("*11 Dec* (1/") and all(len(p) <= 1500 for p in posts)
    assert len(asana.moves) == 30 and f"in {len(posts)} messages" in log


def test_if_a_later_part_fails_the_posted_tasks_are_updated_and_the_marker_stays(monkeypatch) -> None:
    monkeypatch.setattr(release_notes.formatting, "MAX_MESSAGE_CHARS", 1500)
    github, asana = many()
    slack = FakeSlack(fail_after=1)

    with pytest.raises(ReleaseNotesError, match="Posted 1 of"):
        deploy(github, asana, slack)

    first = len(split_notes([("Sprints", TASKS)], [], [], NOW)[0].tasks)
    assert len(asana.tagged) == first < 30
    assert github.tags["prod-deployed"] == "old"

    # The next deploy posts only what is missing.
    _, log = deploy(github, asana, FakeSlack())
    assert len(asana.tagged) == 30 and "Already announced" in log


def test_a_long_digest_tags_each_part_after_it_is_posted(monkeypatch) -> None:
    monkeypatch.setattr(release_notes.formatting, "MAX_MESSAGE_CHARS", 1500)
    asana = FakeAsana(*TASKS)
    asana.in_section["sec-sprints-released"] = [t.gid for t in TASKS]

    with pytest.raises(ReleaseNotesError, match="next digest posts the rest"):
        digest(asana, FakeSlack(fail_after=1))
    first = len(asana.tagged)
    assert 0 < first < 30

    slack = FakeSlack()
    digest(asana, slack)
    assert len(asana.tagged) == 30
    assert not any(TASKS[0].name in t for t in notes(slack))  # not posted twice


def test_a_slack_warning_is_logged() -> None:
    github, asana = many(2)
    _, log = deploy(github, asana, FakeSlack(warning="message_truncated"))
    assert "Slack warning on message 1: message_truncated" in log
