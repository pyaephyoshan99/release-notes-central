"""AI matching: deployed PRs without an Asana link are linked to their tasks by Claude."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fakes import SPRINTS, SUPPORT, FakeAsana, FakeGitHub, FakeMatcher, FakeSlack, link, pr, task
from release_notes import (
    MATCH_SCHEMA,
    AiMatch,
    ClaudeMatcher,
    PrClues,
    ReleaseNotesError,
    match_prompt,
    run_deploy,
)
from test_release_notes import CFG, NOW, T1, T2

T3 = task("1209000000000003", "CASE 10520: Course page is missing", (SUPPORT, "Support Centres"))
NO_LINK = pr(7, title="Fix course page navigation", branch="fix/course-nav")


def notes(slack):
    return [text for channel, text in slack.posts if channel == "C_NOTES"]


def alerts(slack):
    return [text for channel, text in slack.posts if channel == "C_ALERTS"]


def deploy(github, asana, slack, matcher, cfg=CFG, dry_run=False):
    lines: list[str] = []
    code = run_deploy(cfg, github, asana, slack, NOW, dry_run, log=lines.append, matcher=matcher)
    return code, "\n".join(lines)


def test_a_pr_without_a_link_is_matched_by_ai_posted_moved_and_commented() -> None:
    github = FakeGitHub(commits={"c1": [NO_LINK]})
    asana, slack = FakeAsana(T1, T3), FakeSlack()
    matcher = FakeMatcher(AiMatch(7, (T3.gid,), "high", "Same course page navigation fix."))

    code, out = deploy(github, asana, slack, matcher)

    assert code == 0
    assert "Course page is missing" in slack.posts[0][1]
    assert (T3.gid, "sec-support-released") in asana.moves
    assert asana.comments and asana.comments[0][0] == T3.gid
    assert "pull request #7" in asana.comments[0][1] and "Same course page" in asana.comments[0][1]
    assert "AI: PR #7 -> CASE 10520" in out


def test_a_pasted_link_wins_and_is_not_sent_to_the_ai() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))]})
    matcher = FakeMatcher()

    deploy(github, FakeAsana(T1), FakeSlack(), matcher)

    assert matcher.calls == []


def test_only_unlinked_prs_go_to_the_ai_with_their_files_and_commits() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [NO_LINK]})
    matcher = FakeMatcher(AiMatch(7, (T3.gid,), "high", "x"))

    deploy(github, FakeAsana(T1, T3), FakeSlack(), matcher)

    prs, _ = matcher.calls[0]
    assert [c.pr.number for c in prs] == [7]
    assert prs[0].files == ["src/feature_7.py"] and prs[0].commits == ["Commit for PR 7"]


def test_a_medium_match_is_not_used_by_default_but_is_logged() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [NO_LINK]}), FakeAsana(T3), FakeSlack()

    code, out = deploy(github, asana, slack, FakeMatcher(AiMatch(7, (T3.gid,), "medium", "Maybe.")))

    assert code == 0
    assert notes(slack) == [] and asana.moves == []
    assert "not used, below AI_MIN_CONFIDENCE=high" in out
    # The alert names the PR and the AI's best guess, so someone can link it.
    (alert,) = alerts(slack)
    assert "#7 Fix course page navigation" in alert and "best guess" in alert
    assert "CASE 10520" in alert and "(medium)" in alert


def test_a_medium_match_is_used_when_the_threshold_is_medium() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [NO_LINK]}), FakeAsana(T3), FakeSlack()
    cfg = replace(CFG, ai_min_confidence="medium")

    deploy(github, asana, slack, FakeMatcher(AiMatch(7, (T3.gid,), "medium", "Likely.")), cfg=cfg)

    assert "Course page is missing" in slack.posts[0][1]


def test_task_ids_the_ai_invents_are_ignored() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [NO_LINK]}), FakeAsana(T3), FakeSlack()

    deploy(github, asana, slack, FakeMatcher(AiMatch(7, ("1209999999999999",), "high", "x")))

    assert notes(slack) == [] and asana.moves == []


def test_released_and_announced_tasks_are_not_candidates() -> None:
    posted = task("1209000000000004", "Already announced", (SPRINTS, "Sprints"), tags=("release-noted",))
    asana = FakeAsana(T1, T3, posted)
    asana.section_of[T1.gid] = "Released - Prd Deployed"
    matcher = FakeMatcher()

    deploy(FakeGitHub(commits={"c1": [NO_LINK]}), asana, FakeSlack(), matcher)

    _, candidates = matcher.calls[0]
    assert [c.task.gid for c in candidates] == [T3.gid]


def test_an_ai_failure_changes_nothing_so_the_next_deploy_retries() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [NO_LINK]}), FakeAsana(T3), FakeSlack()

    with pytest.raises(ReleaseNotesError, match="Anthropic API error"):
        deploy(github, asana, slack, FakeMatcher(fail="AI matching: Anthropic API error 529"))

    assert slack.posts == [] and asana.moves == []
    assert github.tags["prod-deployed"] == "old"


def test_digest_mode_with_ai_moves_and_comments_but_posts_nothing() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [NO_LINK]}), FakeAsana(T3), FakeSlack()
    cfg = replace(CFG, mode="digest")

    deploy(github, asana, slack, FakeMatcher(AiMatch(7, (T3.gid,), "high", "x")), cfg=cfg)

    assert slack.posts == []
    assert asana.moves == [(T3.gid, "sec-support-released")]
    assert [gid for gid, _ in asana.comments] == [T3.gid]


def test_a_dry_run_shows_the_ai_match_and_changes_nothing() -> None:
    github, asana, slack = FakeGitHub(commits={"c1": [NO_LINK]}), FakeAsana(T3), FakeSlack()

    _, out = deploy(github, asana, slack, FakeMatcher(AiMatch(7, (T3.gid,), "high", "x")), dry_run=True)

    assert "AI: PR #7 -> CASE 10520" in out and "DRY RUN" in out
    assert slack.posts == [] and asana.moves == [] and asana.comments == []


def test_the_prompt_lists_candidates_and_pull_requests() -> None:
    clue = PrClues(NO_LINK, ["web/course/nav.tsx"], ["Fix nav"])
    asana = FakeAsana(T3)

    text = match_prompt([clue], asana.open_tasks(SUPPORT, "x"))

    assert f"id: {T3.gid}" in text and "Course page is missing" in text
    assert "PR #7" in text and "web/course/nav.tsx" in text and "fix/course-nav" in text


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def claude_with(response) -> tuple[ClaudeMatcher, FakeMessages]:
    matcher = ClaudeMatcher(api_key="test-key")
    messages = FakeMessages(response)
    matcher.client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    return matcher, messages


def test_the_claude_request_asks_for_json_matching_the_schema() -> None:
    answer = {"matches": [{"pr_number": 7, "task_ids": [T3.gid], "confidence": "high", "reason": "x"}]}
    response = SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(answer))]
    )
    matcher, messages = claude_with(response)

    matches = matcher.match([PrClues(NO_LINK, [], [])], [])

    assert matches == [AiMatch(7, (T3.gid,), "high", "x")]
    assert messages.kwargs["model"] == "claude-opus-5-5"
    assert messages.kwargs["output_config"]["format"] == {"type": "json_schema", "schema": MATCH_SCHEMA}
    assert messages.kwargs["fallbacks"] == "default"


def test_a_declined_claude_request_is_an_error() -> None:
    matcher, _ = claude_with(SimpleNamespace(stop_reason="refusal", content=[]))

    with pytest.raises(ReleaseNotesError, match="declined"):
        matcher.match([PrClues(NO_LINK, [], [])], [])
