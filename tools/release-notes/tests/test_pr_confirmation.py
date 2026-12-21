"""Confirmation at PR time, partial releases ("(part)") and the unmatched-PR alert."""

from dataclasses import replace

import pytest

from fakes import SPRINTS, FakeAsana, FakeGitHub, FakeMatcher, FakeSlack, link, pr, task
from release_notes import (
    MATCH_SCHEMA,
    SUGGESTION_END,
    SUGGESTION_START,
    AiMatch,
    PrClues,
    ReleaseNotesError,
    match_prompt,
    parse_matches,
    main,
    partial_task_ids,
    put_suggestion,
    run_deploy,
    run_suggest,
    says_no_task,
)
from test_release_notes import CFG, NOW, T1, T2

T5 = task("1209000000000005", "Let users choose a notification sound", (SPRINTS, "Sprints"))
TEMPLATE = "## What changed\n\nAdds a sound picker.\n\nAsana: <!-- paste the task link -->\n"


def notes(slack):
    return [text for channel, text in slack.posts if channel == "C_NOTES"]


def alerts(slack):
    return [text for channel, text in slack.posts if channel == "C_ALERTS"]


def suggest(github, asana, matcher, number=9, title_changed=False, dry_run=False, action=""):
    lines: list[str] = []
    code = run_suggest(CFG, github, asana, matcher, number, title_changed, NOW, dry_run,
                       log=lines.append, action=action)
    return code, "\n".join(lines)


def open_pr(body=TEMPLATE, title="Add notification sound option to settings", **kw):
    github = FakeGitHub()
    github.open_pulls[9] = replace(pr(9, title=title, body=body, **kw), merged_at="", state="open")
    return github


def deploy(github, asana, slack, matcher=None, cfg=CFG, dry_run=False):
    lines: list[str] = []
    code = run_deploy(cfg, github, asana, slack, NOW, dry_run, log=lines.append, matcher=matcher)
    return code, "\n".join(lines)


# ---------------------------------------------------------------- parsing


def test_asana_none_on_its_own_line_means_no_task() -> None:
    assert says_no_task("Refactor\n\nAsana: none\n")
    assert says_no_task("asana:NONE")
    assert not says_no_task("Asana: https://app.asana.com/0/1/2")
    assert not says_no_task("> write `Asana: none` if there is no task")  # an instruction, not an answer


def test_part_after_a_link_marks_that_task_partial_only() -> None:
    text = f"{link(T1.gid)} (part)\n{link(T2.gid)}"
    assert partial_task_ids(text) == {T1.gid}
    assert partial_task_ids(f"{link(T1.gid)} (Partial)") == {T1.gid}
    # Linked once as part and once in full: the full link wins.
    assert partial_task_ids(f"{link(T1.gid)} (part)\n{link(T1.gid)}") == set()


# ---------------------------------------------------------------- PR-time suggestion


def test_a_new_pr_without_a_link_gets_the_ai_suggestion_in_its_description() -> None:
    github, asana = open_pr(), FakeAsana(T1, T5)
    matcher = FakeMatcher(AiMatch(9, (T5.gid,), "high", "Same notification sound picker."))

    code, out = suggest(github, asana, matcher)

    assert code == 0
    (number, body), = github.bodies
    assert number == 9
    assert body.startswith("## What changed\n\nAdds a sound picker.\n\n")  # the author's text is kept
    assert "Asana: <!--" not in body                                       # the empty line is replaced
    assert f"Asana: {T5.url}" in body
    assert "Suggested by AI (high)" in body and "notification sound" in body
    assert "- [ ] Only part of this task" in body                          # one-click answers,
    assert "- [ ] This PR has no Asana task" in body                       # unticked by default
    # At deploy the suggestion is an ordinary link, so no AI is needed then.
    assert github.open_pulls[9].asana_task_ids == [T5.gid]


def test_no_confident_match_asks_for_the_link_without_a_guessed_link() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    matcher = FakeMatcher(AiMatch(9, (T5.gid,), "medium", "Maybe the sound task."))

    suggest(github, asana, matcher)

    body = github.bodies[0][1]
    assert "Asana: ?" in body and "no confident match" in body
    assert "Best guess" in body and "notification sound" in body
    assert github.open_pulls[9].asana_task_ids == []  # nothing is linked on a guess


def test_a_link_or_none_written_by_a_person_is_never_touched() -> None:
    for body in (link(T1.gid), "Asana: none"):
        github, matcher = open_pr(body=body), FakeMatcher()
        code, _ = suggest(github, FakeAsana(T1, T5), matcher)
        assert code == 0 and github.bodies == [] and matcher.calls == []


def test_editing_the_description_does_not_ask_the_ai_again() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    suggest(github, asana, FakeMatcher(AiMatch(9, (T5.gid,), "medium", "Maybe.")))
    matcher = FakeMatcher(AiMatch(9, (T5.gid,), "high", "Now sure."))

    _, out = suggest(github, asana, matcher)  # the author edits the description

    assert matcher.calls == [] and "already has a suggestion" in out


def test_a_new_title_replaces_the_old_suggestion_in_place() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    suggest(github, asana, FakeMatcher(AiMatch(9, (T5.gid,), "medium", "Maybe.")))

    suggest(github, asana, FakeMatcher(AiMatch(9, (T5.gid,), "high", "Sure.")), title_changed=True)

    body = github.open_pulls[9].body
    assert body.count(SUGGESTION_START) == 1 and body.count(SUGGESTION_END) == 1
    assert f"Asana: {T5.url}" in body and "Asana: ?" not in body


def test_without_a_template_line_the_suggestion_is_appended() -> None:
    assert put_suggestion("Fixes the thing.", "BLOCK") == "Fixes the thing.\n\nBLOCK"
    assert put_suggestion("", "BLOCK") == "BLOCK"


def test_a_closed_pr_or_ai_off_changes_nothing() -> None:
    github = open_pr()
    github.open_pulls[9] = replace(github.open_pulls[9], state="closed")
    assert suggest(github, FakeAsana(T5), FakeMatcher())[0] == 0 and github.bodies == []

    github = open_pr()
    code, out = suggest(github, FakeAsana(T5), None)
    assert code == 0 and github.bodies == [] and "AI matching is off" in out


def test_a_dry_run_shows_the_suggestion_and_writes_nothing() -> None:
    github = open_pr()
    _, out = suggest(github, FakeAsana(T5), FakeMatcher(AiMatch(9, (T5.gid,), "high", "x")), dry_run=True)
    assert github.bodies == [] and f"Asana: {T5.url}" in out


# ---------------------------------------------------------------- partial releases


def test_a_part_pr_does_not_move_its_task_but_comments_that_it_is_live() -> None:
    github = FakeGitHub(commits={"c1": [pr(3, title="Sound picker UI", body=f"{link(T5.gid)} (part)")]})
    asana, slack = FakeAsana(T5), FakeSlack()

    code, out = deploy(github, asana, slack)

    assert code == 0
    assert asana.moves == []
    (note,) = notes(slack)  # listed as partly live, not as released
    assert "*Partly live*" in note and "#3 Sound picker UI" in note
    (gid, text), = asana.comments
    assert gid == T5.gid and "pull request #3" in text and "only part of the task" in text
    assert "is only part of it" in out
    assert github.tags["prod-deployed"] == "new"


def test_the_final_pr_moves_the_task_even_if_a_part_pr_ships_with_it() -> None:
    github = FakeGitHub(commits={
        "c1": [pr(3, title="Sound picker UI", body=f"{link(T5.gid)} (part)")],
        "c2": [pr(4, title="Sound picker API", body=link(T5.gid))],
    })
    asana, slack = FakeAsana(T5), FakeSlack()

    deploy(github, asana, slack)

    assert asana.moves == [(T5.gid, "sec-sprints-released")]
    assert "notification sound" in notes(slack)[0]
    assert asana.comments == []  # released, so no "part is live" comment


def test_part_prs_in_digest_mode_also_only_comment() -> None:
    github = FakeGitHub(commits={"c1": [pr(3, body=f"{link(T5.gid)} (part)")]})
    asana = FakeAsana(T5)

    deploy(github, asana, FakeSlack(), cfg=replace(CFG, mode="digest"))

    assert asana.moves == [] and len(asana.comments) == 1


# ---------------------------------------------------------------- unmatched alert


def test_deployed_prs_without_a_task_are_reported_to_the_alert_channel() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [pr(2, title="Add rate limit")]})
    slack = FakeSlack()

    deploy(github, FakeAsana(T1), slack)

    (alert,) = alerts(slack)
    assert "1 deployed PR(s) in acme/app have no Asana task" in alert
    assert "<https://github.com/acme/app/pull/2|#2 Add rate limit>" in alert
    assert "To copy" not in alert


def test_asana_none_prs_are_not_reported_or_sent_to_the_ai() -> None:
    github = FakeGitHub(commits={"c1": [pr(2, title="Bump deps", body="Asana: none")]})
    slack, matcher = FakeSlack(), FakeMatcher()

    _, out = deploy(github, FakeAsana(T1), slack, matcher=matcher)

    assert alerts(slack) == [] and matcher.calls == []
    assert "PR #2 has no task (Asana: none)" in out


def test_the_unmatched_alert_can_be_turned_off_and_is_not_sent_in_a_dry_run() -> None:
    commits = {"c1": [pr(2, title="Add rate limit")]}
    slack = FakeSlack()
    deploy(FakeGitHub(commits=commits), FakeAsana(), slack, cfg=replace(CFG, alert_unmatched=False))
    assert alerts(slack) == []

    _, out = deploy(FakeGitHub(commits=commits), FakeAsana(), slack, dry_run=True)
    assert alerts(slack) == [] and "DRY RUN: would alert" in out


def test_a_failed_run_sends_no_unmatched_alert() -> None:
    github = FakeGitHub(commits={"c1": [pr(1, body=link(T1.gid))], "c2": [pr(2, title="Add rate limit")]})
    slack = FakeSlack(fail="channel_not_found")

    with pytest.raises(ReleaseNotesError):
        deploy(github, FakeAsana(T1), slack)

    assert alerts(slack) == []  # the failure alert (sent by main) is enough


def test_suggest_without_secrets_skips_quietly(monkeypatch, tmp_path) -> None:
    """A PR from a fork gets no secrets: the check passes and says why it did nothing."""
    for name in ("ASANA_TOKEN", "ANTHROPIC_API_KEY", "SLACK_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert main(["--suggest", "9", "--env-file", str(tmp_path / "none.env")]) == 0


# ---------------------------------------------------------------- draft PR flow


def test_a_draft_pr_suggestion_says_to_click_ready_for_review() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.open_pulls[9] = replace(github.open_pulls[9], draft=True)

    suggest(github, asana, FakeMatcher(AiMatch(9, (T5.gid,), "high", "Same picker.")))

    body = github.open_pulls[9].body
    assert f"Asana: {T5.url}" in body and "Ready for review" in body


def test_a_ready_pr_suggestion_has_no_ready_hint() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    suggest(github, asana, FakeMatcher(AiMatch(9, (T5.gid,), "high", "Same picker.")))
    assert "Ready for review" not in github.open_pulls[9].body


def test_ready_for_review_without_a_task_gets_a_reminder_not_a_new_ai_call() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.open_pulls[9] = replace(github.open_pulls[9], draft=True)
    suggest(github, asana, FakeMatcher(AiMatch(9, (T5.gid,), "medium", "Maybe.")))  # "Asana: ?"
    github.open_pulls[9] = replace(github.open_pulls[9], draft=False)
    matcher = FakeMatcher()

    code, out = suggest(github, asana, matcher, action="ready_for_review")

    assert code == 0 and matcher.calls == []
    (number, text), = github.pr_comments
    assert number == 9 and "Asana: ?" in text and "This PR has no Asana task" in text


def test_ready_for_review_with_a_confirmed_task_says_nothing() -> None:
    github = open_pr(body=link(T5.gid))
    suggest(github, FakeAsana(T5), FakeMatcher(), action="ready_for_review")
    assert github.pr_comments == [] and github.bodies == []


def test_ready_for_review_with_no_suggestion_yet_suggests_now() -> None:
    github = open_pr()  # e.g. the bot was not set up when the draft was opened
    suggest(github, FakeAsana(T5), FakeMatcher(AiMatch(9, (T5.gid,), "high", "x")),
            action="ready_for_review")
    assert f"Asana: {T5.url}" in github.open_pulls[9].body and github.pr_comments == []


# ---------------------------------------------------------------- checkboxes and AI pre-tick

PART_TICKED = "- [x] Only part of this task: don't move it to Released when this PR is deployed"
NONE_TICKED = "- [x] This PR has no Asana task"


def test_the_ai_pre_ticks_only_part_when_it_thinks_the_pr_is_partial() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    matcher = FakeMatcher(AiMatch(9, (T5.gid,), "high", "UI only; the API is missing.", partial=True))

    suggest(github, asana, matcher)

    body = github.open_pulls[9].body
    assert PART_TICKED in body and "- [ ] This PR has no Asana task" in body
    assert "untick it if this PR completes the task" in body
    assert github.open_pulls[9].partial_task_ids == {T5.gid}


def test_ticking_only_part_in_the_description_keeps_the_task_where_it_is() -> None:
    body = f"{link(T5.gid)}\n{PART_TICKED}\n- [ ] This PR has no Asana task"
    github = FakeGitHub(commits={"c1": [pr(3, title="Sound picker UI", body=body)]})
    asana, slack = FakeAsana(T5), FakeSlack()

    deploy(github, asana, slack)

    assert asana.moves == [] and alerts(slack) == []
    assert len(notes(slack)) == 1 and "*Partly live*" in notes(slack)[0]
    assert asana.comments[0][0] == T5.gid


def test_unticked_boxes_change_nothing() -> None:
    body = f"{link(T5.gid)}\n- [ ] Only part of this task: x\n- [ ] This PR has no Asana task"
    github = FakeGitHub(commits={"c1": [pr(3, body=body)]})
    asana = FakeAsana(T5)

    deploy(github, asana, FakeSlack())

    assert asana.moves == [(T5.gid, "sec-sprints-released")]


def test_ticking_no_task_wins_over_a_suggested_link() -> None:
    body = f"{link(T5.gid)}\n- [ ] Only part of this task: x\n{NONE_TICKED}"
    github = FakeGitHub(commits={"c1": [pr(3, title="Bump deps", body=body)]})
    asana, slack, matcher = FakeAsana(T5), FakeSlack(), FakeMatcher()

    _, out = deploy(github, asana, slack, matcher=matcher)

    assert asana.moves == [] and alerts(slack) == [] and matcher.calls == []
    assert "PR #3 has no task" in out


def test_ticking_no_task_on_a_pr_stops_further_suggestions() -> None:
    github = open_pr(body=f"Asana: ?\n{NONE_TICKED}")
    matcher = FakeMatcher()
    _, out = suggest(github, FakeAsana(T5), matcher)
    assert matcher.calls == [] and github.bodies == [] and "no task" in out


def test_a_partial_ai_match_at_deploy_does_not_move_the_task() -> None:
    github = FakeGitHub(commits={"c1": [pr(7, title="Sound picker UI")]})
    asana, slack = FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(AiMatch(7, (T5.gid,), "high", "UI only.", partial=True))

    _, out = deploy(github, asana, slack, matcher=matcher)

    assert asana.moves == [] and alerts(slack) == []
    assert asana.comments and asana.comments[0][0] == T5.gid
    assert "(high, only part of it)" in out


def test_the_ai_is_asked_about_partial_work_and_told_the_repository() -> None:
    match = MATCH_SCHEMA["properties"]["matches"]["items"]
    assert "partial" in match["required"] and match["properties"]["partial"] == {"type": "boolean"}
    prompt = match_prompt([PrClues(pr(7), ["web/Settings.jsx"], ["UI"], "acme/web")], [])
    assert "repository: acme/web" in prompt
    (m,) = parse_matches({"matches": [{"pr_number": 7, "task_ids": ["1"], "confidence": "high",
                                       "reason": "x", "partial": True}]})
    assert m.partial
