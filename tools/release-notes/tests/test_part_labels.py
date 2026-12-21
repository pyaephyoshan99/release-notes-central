"""Partly live pieces name their part of the product ("Frontend", "Backend"...), as the AI
detects it or as the PR description says."""

from fakes import FakeAsana, FakeGitHub, FakeMatcher, FakeSlack, link, pr
from release_notes import (
    MATCH_SCHEMA,
    PART_LABELS,
    AiMatch,
    clean_label,
    earlier_work,
    format_notes,
    parse_matches,
    part_box,
    part_label,
    run_deploy,
)
from test_digest import DIGEST, THURSDAY, digest
from test_pr_confirmation import T5, notes, open_pr, suggest
from test_release_notes import CFG, NOW

BOX_FE = f"- [x] {part_box('Frontend')}"

def deploy(github, asana, slack, matcher=None, cfg=CFG):
    lines: list[str] = []
    code = run_deploy(cfg, github, asana, slack, NOW, False, log=lines.append, matcher=matcher)
    return code, "\n".join(lines)

# ---------------------------------------------------------------- reading the label

def test_the_box_names_the_part_and_still_counts_as_ticked() -> None:
    assert part_box("Frontend").startswith("Only part of this task (Frontend): don't move it")
    assert part_box("") == part_box("Other") == "Only part of this task: don't move it to Released when this PR is deployed"
    piece = pr(3, body=f"{link(T5.gid)}\n{BOX_FE}")
    assert piece.partial_task_ids == {T5.gid}
    assert piece.part_label == "Frontend"

def test_a_person_can_edit_the_word_or_write_it_after_a_link() -> None:
    assert part_label(f"- [x] Only part of this task (Payments UI): don't move it") == "Payments UI"
    assert part_label(f"{link(T5.gid)} (part: Backend)") == "Backend"
    assert part_label(f"{link(T5.gid)} (part)") == ""
    assert pr(4, body=f"{link(T5.gid)} (part - Mobile)").partial_task_ids == {T5.gid}

def test_other_and_empty_labels_are_not_shown() -> None:
    assert clean_label("Other") == clean_label("") == clean_label(None) == ""
    assert clean_label("  Full   stack ") == "Full stack"

def test_the_ai_must_answer_a_part_from_the_fixed_list() -> None:
    item = MATCH_SCHEMA["properties"]["matches"]["items"]
    assert "part" in item["required"] and item["properties"]["part"]["enum"] == list(PART_LABELS)
    (m,) = parse_matches({"matches": [{"pr_number": 3, "task_ids": ["1"], "confidence": "high",
                                       "reason": "r", "partial": True, "part": "Backend"}]})
    assert m.part == "Backend"
    (m,) = parse_matches({"matches": [{"pr_number": 3, "task_ids": [], "confidence": "none",
                                       "reason": "r", "partial": False, "part": "Other"}]})
    assert m.part == ""

# ---------------------------------------------------------------- PR-time suggestion

def test_the_suggestion_names_the_part_in_the_box() -> None:
    github, asana = open_pr(), FakeAsana(T5)
    matcher = FakeMatcher(AiMatch(9, (T5.gid,), "high", "Only the picker screen.", partial=True, part="Frontend"))

    suggest(github, asana, matcher)

    (_, body), = github.bodies
    assert "- [x] Only part of this task (Frontend): don't move it" in body
    assert "edit the word if it is wrong" in body
    assert github.open_pulls[9].part_label == "Frontend"

# ---------------------------------------------------------------- deploy

def test_a_labelled_piece_names_its_part_in_slack_and_in_asana() -> None:
    piece = pr(3, title="Add theme picker", body=f"{link(T5.gid)}\n{BOX_FE}")
    github, asana, slack = FakeGitHub(commits={"c1": [piece]}), FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher()

    deploy(github, asana, slack, matcher)

    (note,) = notes(slack)
    assert f"1. <{T5.url}|{T5.name}>: *Frontend* (<{piece.url}|#3 Add theme picker>)" in note
    (_, comment), = asana.comments
    assert comment.startswith("Part of this task is live in production (Frontend): pull request #3 in ")
    assert matcher.parts_calls == []  # the label was in the PR: no AI call

def test_a_piece_the_ai_linked_at_deploy_uses_the_ais_part() -> None:
    piece = pr(4, title="Add theme API", body="")
    github, asana, slack = FakeGitHub(commits={"c1": [piece]}), FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(AiMatch(4, (T5.gid,), "high", "API only.", partial=True, part="Backend"))

    deploy(github, asana, slack, matcher)

    (note,) = notes(slack)
    assert "*Backend* (<" in note
    assert matcher.parts_calls == []

def test_a_pasted_link_without_a_label_asks_the_ai_briefly() -> None:
    piece = pr(3, title="Add theme picker", body=f"{link(T5.gid)} (part)")
    github, asana, slack = FakeGitHub(commits={"c1": [piece]}), FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(parts_answer={3: "Frontend"})

    deploy(github, asana, slack, matcher)

    assert matcher.parts_calls == [[3]]
    assert "*Frontend* (<" in notes(slack)[0]

def test_if_naming_the_part_fails_the_piece_is_listed_without_it() -> None:
    piece = pr(3, title="Add theme picker", body=f"{link(T5.gid)} (part)")
    github, asana, slack = FakeGitHub(commits={"c1": [piece]}), FakeAsana(T5), FakeSlack()
    matcher = FakeMatcher(fail_parts="could not reach the Anthropic API.")

    code, out = deploy(github, asana, slack, matcher)

    assert code == 0 and "listed without it" in out
    assert f"{T5.name}>: <{piece.url}|#3 Add theme picker>" in notes(slack)[0]
    assert asana.comments[0][1].startswith("Part of this task is live in production: pull request #3")

def test_without_ai_a_piece_without_a_label_is_listed_as_before() -> None:
    piece = pr(3, title="Add theme picker", body=f"{link(T5.gid)} (part)")
    github, asana, slack = FakeGitHub(commits={"c1": [piece]}), FakeAsana(T5), FakeSlack()

    deploy(github, asana, slack)

    assert f"{T5.name}>: <{piece.url}|#3 Add theme picker>" in notes(slack)[0]

# ---------------------------------------------------------------- digest and earlier work

def test_the_digest_reads_the_part_back_from_new_and_old_comments() -> None:
    asana, slack = FakeAsana(T5), FakeSlack()
    piece = pr(3, title="Add theme picker", body=f"{link(T5.gid)}\n{BOX_FE}")
    run_deploy(DIGEST, FakeGitHub(commits={"c1": [piece]}), asana, FakeSlack(), THURSDAY, False,
               log=lambda _: None)
    # A comment written before part labels existed is still read.
    asana.comments.append((T5.gid, "Part of this task is live in production: pull request #2 in "
                                   "acme/api: Add theme table\nhttps://github.com/acme/api/pull/2\n"))

    digest(asana, slack)

    (note,) = notes(slack)
    assert "*Frontend* (<" in note and "<https://github.com/acme/api/pull/2|#2 Add theme table>" in note

def test_the_ai_sees_the_part_of_earlier_pieces() -> None:
    comment = ("Part of this task is live in production (Frontend): pull request #3 in acme/web: "
               "Add theme picker\nhttps://github.com/acme/web/pull/3\n")
    (line,) = earlier_work(CFG, [], [comment], T5.gid, 9)
    assert line == "#3 in acme/web (live in production, marked only part, Frontend): Add theme picker"

def test_plain_text_names_the_part_too() -> None:
    from release_notes import PartlyLive, format_plain
    p = PartlyLive(T5, (("Backend", "#4 Add theme API", "u"),))
    assert f"{T5.name}: Backend (#4 Add theme API)" in format_plain([], [], NOW, [p])
    assert "*Backend* (<u|#4 Add theme API>)" in format_notes([], [], NOW, [p])
