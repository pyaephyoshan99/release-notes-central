"""The real GitHub, Asana and Slack clients over a fake HTTP session. No network."""

import pytest
from slack_sdk.errors import SlackApiError

from release_notes import Asana, GitHub, ReleaseNotesError, Slack


class Response:
    def __init__(self, status: int, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        return self._body


class Session:
    """Answers each (method, url-suffix) from a script, and records the calls."""

    def __init__(self, routes: dict[tuple[str, str], list[Response]]):
        self.routes, self.calls, self.headers = routes, [], {}

    def _call(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        for (m, suffix), answers in self.routes.items():
            if m == method and url.endswith(suffix):
                return answers.pop(0) if len(answers) > 1 else answers[0]
        raise AssertionError(f"unexpected {method} {url}")

    def get(self, url, **kw):
        return self._call("GET", url, **kw)

    def post(self, url, **kw):
        return self._call("POST", url, **kw)

    def patch(self, url, **kw):
        return self._call("PATCH", url, **kw)


def github(routes) -> tuple[GitHub, Session]:
    session = Session(routes)
    return GitHub("secret-token", "acme/app", session=session), session


def test_annotated_tag_is_followed_to_its_commit() -> None:
    gh, _ = github({
        ("GET", "/git/ref/tags/prod-deployed"): [Response(200, {"object": {"type": "tag", "sha": "t1"}})],
        ("GET", "/git/tags/t1"): [Response(200, {"object": {"type": "commit", "sha": "c1"}})],
    })
    assert gh.tag_sha("prod-deployed") == "c1"


def test_a_missing_tag_is_none() -> None:
    gh, _ = github({("GET", "/git/ref/tags/prod-deployed"): [Response(404, {"message": "Not Found"})]})
    assert gh.tag_sha("prod-deployed") is None


def test_set_tag_creates_it_when_it_does_not_exist() -> None:
    gh, session = github({
        ("PATCH", "/git/refs/tags/prod-deployed"): [Response(422, {"message": "Reference does not exist"})],
        ("POST", "/git/refs"): [Response(201, {})],
    })
    gh.set_tag("prod-deployed", "abc")
    assert session.calls[-1][2]["json"] == {"ref": "refs/tags/prod-deployed", "sha": "abc"}


def test_compare_follows_pages() -> None:
    page1 = {"status": "ahead", "total_commits": 101, "commits": [{"sha": f"s{i}"} for i in range(100)]}
    page2 = {"status": "ahead", "total_commits": 101, "commits": [{"sha": "s100"}]}
    gh, _ = github({("GET", "/compare/old...new"): [Response(200, page1), Response(200, page2)]})

    status, shas = gh.compare("old", "new")

    assert status == "ahead" and len(shas) == 101 and shas[-1] == "s100"


def test_only_merged_pulls_are_returned() -> None:
    gh, _ = github({("GET", "/commits/c1/pulls"): [Response(200, [
        {"number": 1, "merged_at": "2026-12-11T00:00:00Z", "head": {"ref": "b"}},
        {"number": 2, "merged_at": None},
    ])]})
    assert [p.number for p in gh.merged_pulls_for_commit("c1")] == [1]


def test_errors_carry_the_api_message_and_never_the_token() -> None:
    gh, _ = github({("GET", "/compare/a...b"): [Response(401, {"message": "Bad credentials"})]})

    with pytest.raises(ReleaseNotesError) as error:
        gh.compare("a", "b")

    assert "Bad credentials" in str(error.value)
    assert "secret-token" not in str(error.value)


def test_asana_task_and_section_lookup() -> None:
    session = Session({
        ("GET", "/tasks/77"): [Response(200, {"data": {
            "gid": "77", "name": "Fix", "permalink_url": "https://app.asana.com/0/1/77",
            "tags": [{"name": "release-noted"}], "projects": [{"gid": "1", "name": "Sprints"}],
            "workspace": {"gid": "9"}}})],
        ("GET", "/projects/1/sections"): [Response(200, {"data": [
            {"gid": "s1", "name": "Released - Prd Deployed "}], "next_page": None})],
        ("GET", "/tasks/404"): [Response(404, {"errors": [{"message": "Not found"}]})],
    })
    asana = Asana("secret", session=session)

    t = asana.task("77")

    assert (t.name, t.tags, t.projects, t.workspace) == ("Fix", ("release-noted",), (("1", "Sprints"),), "9")
    assert asana.section("1", "released - prd deployed") == "s1"
    assert asana.task("404") is None


class FailingClient:
    def chat_postMessage(self, **kwargs):
        raise SlackApiError("failed", {"ok": False, "error": "channel_not_found"})


def test_slack_failure_becomes_a_release_notes_error() -> None:
    with pytest.raises(ReleaseNotesError, match="channel_not_found"):
        Slack("x", client=FailingClient()).post("C1", "hi")
