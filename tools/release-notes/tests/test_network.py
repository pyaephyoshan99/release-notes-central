"""Passing network failures: retried where that is safe, otherwise a clear ReleaseNotesError
(which alerts Slack) instead of a raw Python error. Uses a real local server, no internet."""

import socket
import socketserver
import threading
import urllib.error

import pytest

from release_notes import RETRY, ApiSession, ReleaseNotesError, Slack, send_alert

FAST = RETRY.new(backoff_factor=0)  # same rules, no waiting between tries


class Server:
    """Answers each request with the next scripted action: "drop" closes the connection
    without a response (as GitHub did), or (status, extra headers)."""

    def __init__(self, *actions):
        self.actions, self.seen = list(actions), []
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = self.request.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                outer.seen.append(data.split(b" ", 1)[0].decode())
                action = outer.actions.pop(0) if len(outer.actions) > 1 else outer.actions[0]
                if action == "drop":
                    return  # close without answering
                status, headers = action
                body = b'{"ok": true}'
                extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                self.request.sendall(
                    f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n{extra}"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
                )

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/x"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def serve():
    servers = []

    def start(*actions):
        servers.append(Server(*actions))
        return servers[-1]

    yield start
    for s in servers:
        s.close()


def test_a_dropped_read_is_retried_and_succeeds(serve) -> None:
    srv = serve("drop", (200, {}))
    r = ApiSession("GitHub", FAST).get(srv.url, timeout=5)
    assert r.status_code == 200 and srv.seen == ["GET", "GET"]


def test_passing_server_errors_and_rate_limits_are_retried(serve) -> None:
    srv = serve((503, {}), (429, {"Retry-After": "0"}), (200, {}))
    r = ApiSession("Asana", FAST).get(srv.url, timeout=5)
    assert r.status_code == 200 and len(srv.seen) == 3


def test_out_of_tries_the_last_answer_is_returned_for_its_error_message(serve) -> None:
    srv = serve((503, {}))
    r = ApiSession("GitHub", FAST).get(srv.url, timeout=5)
    assert r.status_code == 503 and len(srv.seen) == 4  # first try + 3 retries


def test_a_write_whose_answer_was_lost_is_not_sent_again(serve) -> None:
    srv = serve("drop", (200, {}))
    with pytest.raises(ReleaseNotesError) as e:
        ApiSession("Asana", FAST).post(srv.url, json={"text": "Part of this task is live"}, timeout=5)
    assert srv.seen == ["POST"]  # never twice: it may have worked, a second comment would repeat it
    assert "Could not reach Asana" in str(e.value) and "re-run the failed job" in str(e.value)


def test_a_service_that_cannot_be_reached_is_a_clear_error_not_a_crash() -> None:
    with socket.socket() as sock:  # a port with nothing listening
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(ReleaseNotesError) as e:
        ApiSession("GitHub", FAST).get(f"http://127.0.0.1:{port}/x", timeout=5)
    assert str(e.value).startswith("Could not reach GitHub (ConnectionError on GET after retrying)")


def test_the_retry_rules() -> None:
    assert RETRY.total == 4 and RETRY.read == 3 and RETRY.status == 3
    assert set(RETRY.status_forcelist) == {429, 500, 502, 503, 504}
    assert "POST" not in RETRY.allowed_methods and "PATCH" not in RETRY.allowed_methods
    assert RETRY.raise_on_status is False


def test_slack_network_failures_are_a_release_notes_error_and_never_break_the_alert() -> None:
    class Down:
        def chat_postMessage(self, **kw):
            raise urllib.error.URLError("timed out")

    slack = Slack("x", client=Down())
    with pytest.raises(ReleaseNotesError, match="Could not reach Slack"):
        slack.post("C1", "hi")
    send_alert(slack, "C1", "Release notes failed")  # best effort: must not raise
