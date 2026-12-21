"""When the AI says "only part", the bot asks again with the task's earlier pull requests shown,
so the last piece of a task is not marked "only part" too."""

from dataclasses import replace

import pytest

from fakes import FakeAsana, FakeGitHub, FakeMatcher, FakeSlack, link
from fakes import pr as make_pr
from release_notes import AiMatch, Candidate, PrClues, earlier_work, match_prompt
from test_pr_confirmation import PART_TICKED, T5, deploy, notes, open_pr, suggest
from test_release_notes import CFG

UNTICKED = "- [ ] Only part of this task: don't move it to Released when this PR is deployed"
API_ONLY = AiMatch(9, (T5.gid,), "high", "API only; the settings screen is missing.", partial=True)
FINISHES = AiMatch(9, (T5.gid,), "high", "PR #17 did the screen; this adds the API.", partial=False)


def frontend_pr(**kw):
    """PR #17, the frontend half of T5, merged and marked only part."""
    return replace(make_pr(17, title="Add theme picker", body=f"{link(T5.gid)}\n{PART_TICKED}"),
                   state="closed", **kw)


def test_the_last_piece_is_not_marked_only_part_when_an_earlier_pr_did_the_rest() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.recent = [frontend_pr()]
    matcher = FakeMatcher(API_ONLY, then=(FINISHES,))

    _, out = suggest(github, asana, matcher)

    body = github.open_pulls[9].body
    assert UNTICKED in body and PART_TICKED not in body
    assert "PR #17 did the screen" in body
    assert len(matcher.calls) == 2
    (prs, shown) = matcher.calls[1]
    assert [c.pr.number for c in prs] == [9] and [c.task.gid for c in shown] == [T5.gid]
    assert shown[0].earlier_work == (f"#17 in {CFG.repository} (merged, marked only part): Add theme picker",)
    assert "PR #9 finishes the task" in out


def test_a_first_piece_with_no_earlier_prs_keeps_only_part_and_asks_once() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    matcher = FakeMatcher(API_ONLY, then=(FINISHES,))

    suggest(github, asana, matcher)

    assert PART_TICKED in github.open_pulls[9].body and len(matcher.calls) == 1


def test_work_deployed_from_another_repository_is_found_in_the_task_comments() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    asana.comments.append((T5.gid, "Part of this task is live in production: pull request #4 in "
                                   "acme/web: Add theme picker\nhttps://github.com/acme/web/pull/4\n"
                                   "It is marked as only part of the task..."))
    matcher = FakeMatcher(API_ONLY, then=(FINISHES,))

    suggest(github, asana, matcher)

    (_, shown) = matcher.calls[1]
    assert shown[0].earlier_work == ("#4 in acme/web (live in production, marked only part): Add theme picker",)
    assert UNTICKED in github.open_pulls[9].body


def test_still_only_part_when_the_ai_says_so_again() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.recent = [frontend_pr()]
    matcher = FakeMatcher(API_ONLY, then=(API_ONLY,))

    _, out = suggest(github, asana, matcher)

    assert PART_TICKED in github.open_pulls[9].body and "still only part" in out


def test_if_asking_again_fails_only_part_stays_ticked() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.recent = [frontend_pr()]
    matcher = FakeMatcher(API_ONLY, fail_then="AI matching: could not reach the Anthropic API.")

    code, out = suggest(github, asana, matcher)

    assert code == 0 and PART_TICKED in github.open_pulls[9].body
    assert "could not ask again" in out


def test_a_whole_task_match_does_not_look_for_earlier_prs() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.recent = [frontend_pr()]
    matcher = FakeMatcher(FINISHES)

    suggest(github, asana, matcher)

    assert github.recent_asked == 0 and len(matcher.calls) == 1


def test_earlier_work_counts_only_merged_prs_of_the_same_task() -> None:
    recent = [
        replace(make_pr(9, body=link(T5.gid)), state="open"),                         # this PR
        replace(make_pr(10, body=link(T5.gid)), state="closed", merged_at=""),        # abandoned
        replace(make_pr(11, body=link("1209000000000099")), state="closed"),          # other task
        replace(make_pr(12, title="WIP screen", body=link(T5.gid)), state="open", merged_at=""),  # not live
        replace(make_pr(13, title="Screen", body=link(T5.gid)), state="closed"),      # merged
    ]
    assert earlier_work(CFG, recent, [], T5.gid, 9) == [f"#13 in {CFG.repository} (merged): Screen"]


def test_an_open_pr_for_the_other_piece_does_not_make_this_one_the_last() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.recent = [replace(frontend_pr(), state="open", merged_at="")]
    matcher = FakeMatcher(API_ONLY, then=(FINISHES,))

    suggest(github, asana, matcher)

    assert PART_TICKED in github.open_pulls[9].body and len(matcher.calls) == 1


@pytest.mark.parametrize("answer", [
    AiMatch(9, (), "none", "No task fits.", partial=False),
    AiMatch(9, ("1209000000000099",), "high", "Another task.", partial=False),
    AiMatch(9, (T5.gid,), "medium", "Probably finishes it.", partial=False),
])
def test_asking_again_releases_only_on_a_confident_answer_about_the_same_task(answer) -> None:
    github, asana = open_pr(), FakeAsana(T5)
    github.recent = [frontend_pr()]

    _, out = suggest(github, asana, FakeMatcher(API_ONLY, then=(answer,)))

    assert PART_TICKED in github.open_pulls[9].body and "keeps 'only part'" in out


def test_the_suggestion_does_not_overwrite_an_edit_made_while_the_ai_worked() -> None:
    github, asana = open_pr(), FakeAsana(T5)

    class EditingMatcher(FakeMatcher):
        def match(self, prs, candidates):
            # The author pastes the link while the AI is still working.
            github.open_pulls[9] = replace(github.open_pulls[9], body=f"Fixes it\n{link(T5.gid)}")
            return super().match(prs, candidates)

    _, out = suggest(github, asana, EditingMatcher(FINISHES))

    assert github.bodies == [] and github.open_pulls[9].body == f"Fixes it\n{link(T5.gid)}"
    assert "changed while the AI was working" in out


def test_the_prompt_shows_already_linked_prs() -> None:
    c = Candidate(T5, "In progress", "Screen + API", earlier_work=("#17 in acme/web (merged): UI",))
    prompt = match_prompt([PrClues(make_pr(9), ["api/theme.js"], ["API"], "acme/api")], [c])
    assert "already linked pull requests: #17 in acme/web (merged): UI" in prompt
    assert "already linked" not in match_prompt([], [replace(c, earlier_work=())])


def test_at_deploy_the_last_piece_moves_the_task_even_if_the_ai_first_said_part() -> None:
    backend = make_pr(18, title="Add theme API")  # no link: the AI matches it at deploy
    github = FakeGitHub(commits={"c1": [backend]})
    github.recent = [frontend_pr()]
    github.in_production = {"m17"}  # the frontend shipped in an earlier deploy
    asana, slack = FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(replace(API_ONLY, pr_number=18), then=(replace(FINISHES, pr_number=18),))

    deploy(github, asana, slack, matcher=matcher)

    assert asana.moves == [(T5.gid, "sec-sprints-released")]
    assert any(T5.name in text for text in notes(slack))


def test_at_deploy_a_merged_piece_not_yet_in_production_does_not_count() -> None:
    backend = make_pr(18, title="Add theme API")
    github = FakeGitHub(commits={"c1": [backend]})
    github.recent = [frontend_pr()]  # merged, but after the deployed commit
    asana, slack = FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(replace(API_ONLY, pr_number=18), then=(replace(FINISHES, pr_number=18),))

    deploy(github, asana, slack, matcher=matcher)

    assert asana.moves == [] and len(matcher.calls) == 1  # still only part; no second question


def test_at_deploy_a_piece_shipping_in_the_same_deploy_counts() -> None:
    frontend = replace(make_pr(17, title="Add theme picker", body=f"{link(T5.gid)}\n{PART_TICKED}"),
                       merge_sha="not-checked")
    backend = make_pr(18, title="Add theme API")
    github = FakeGitHub(commits={"c1": [frontend], "c2": [backend]})
    github.recent = [replace(frontend, state="closed")]
    asana, slack = FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(replace(API_ONLY, pr_number=18), then=(replace(FINISHES, pr_number=18),))

    deploy(github, asana, slack, matcher=matcher)

    assert asana.moves == [(T5.gid, "sec-sprints-released")]
