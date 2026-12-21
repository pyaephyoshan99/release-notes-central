"""Asana link formats and Slack escaping."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from release_notes import asana_task_ids, slack_escape
from fakes import SPRINTS, SUPPORT, pr, task
from release_notes import format_notes, format_plain, group_tasks


@pytest.mark.parametrize(
    "text",
    [
        "https://app.asana.com/0/1209000000000001/1209000000000777",
        "https://app.asana.com/0/1209000000000001/1209000000000777/f",
        "https://app.asana.com/1/1100000000000001/project/1209000000000001/task/1209000000000777",
        "https://app.asana.com/1/1100000000000001/task/1209000000000777",
        "https://app.asana.com/1/1100000000000001/project/1209000000000001/task/1209000000000777?focus=true",
        "Asana: <https://app.asana.com/0/1209000000000001/1209000000000777>.",
    ],
)
def test_every_asana_link_format_gives_the_task_id(text: str) -> None:
    assert asana_task_ids(text) == ["1209000000000777"]


def test_a_project_link_is_not_a_task() -> None:
    assert asana_task_ids("https://app.asana.com/0/1209000000000001/list") == []
    assert asana_task_ids("https://app.asana.com/1/1100000000000001/project/1209000000000001") == []


def test_links_in_title_body_and_branch_are_all_read_once_each() -> None:
    ids = asana_task_ids(
        "Fix login https://app.asana.com/0/1/1209000000000001",
        "Asana: https://app.asana.com/1/2/task/1209000000000002\n"
        "Also https://app.asana.com/0/1/1209000000000001/f",
        branch="feature/1209000000000003-login",
    )
    assert ids == ["1209000000000001", "1209000000000002", "1209000000000003"]


def test_short_numbers_in_a_branch_are_not_task_ids() -> None:
    assert asana_task_ids(branch="fix/issue-12345") == []


def test_slack_escaping_of_ampersand_and_angle_brackets() -> None:
    assert slack_escape("Q&A <b> > x") == "Q&amp;A &lt;b&gt; &gt; x"


def test_titles_are_escaped_inside_their_links() -> None:
    groups = [("Sprints", [task("1", "Fix <script> & stuff")])]
    text = format_notes(groups, [], datetime(2026, 12, 11, tzinfo=ZoneInfo("Asia/Bangkok")))
    assert "<https://app.asana.com/0/0/1|Fix &lt;script&gt; &amp; stuff>" in text


def test_message_format_matches_the_team_post() -> None:
    groups = group_tasks(
        [
            task("3", "CASE 10520: Course page is missing from navigation - Open Mat", (SUPPORT, "Support Centres")),
            task("1", "To copy from last cycle", (SPRINTS, "Sprints")),
            task("2", "CASE 10417: To change the error message", (SUPPORT, "Support Centres")),
        ],
        [("Sprints", SPRINTS), ("Support Centres", SUPPORT)],
    )
    when = datetime(2026, 12, 11, 9, tzinfo=ZoneInfo("Asia/Bangkok"))

    assert format_plain(groups, [], when) == (
        "11 Dec\n\nSprints\n1. To copy from last cycle\n   https://app.asana.com/0/0/1\n\n"
        "Support Centres\n"
        "1. CASE 10520: Course page is missing from navigation - Open Mat\n   https://app.asana.com/0/0/3\n"
        "2. CASE 10417: To change the error message\n   https://app.asana.com/0/0/2"
    )


def test_unconfigured_projects_come_after_the_configured_ones() -> None:
    groups = group_tasks(
        [task("1", "Side project", ("333", "Marketing")), task("2", "Sprint work", (SPRINTS, "Sprints"))],
        [("Sprints", SPRINTS), ("Support Centres", SUPPORT)],
    )
    assert [name for name, _ in groups] == ["Sprints", "Marketing"]


def test_a_task_in_two_projects_is_listed_once_under_the_first_configured() -> None:
    both = task("1", "Shared", (SUPPORT, "Support Centres"), (SPRINTS, "Sprints"))
    groups = group_tasks([both], [("Sprints", SPRINTS), ("Support Centres", SUPPORT)])
    assert groups == [("Sprints", [both])]


def test_other_changes_lists_prs_without_a_task() -> None:
    text = format_notes([], [pr(7, title="Bump deps & tidy")], datetime(2026, 12, 11))
    assert "*Other changes*\n1. <https://github.com/acme/app/pull/7|#7 Bump deps &amp; tidy>" in text
