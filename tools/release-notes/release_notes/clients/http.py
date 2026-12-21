"""HTTP session with retries, shared by the GitHub and Asana clients."""

from __future__ import annotations

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ..errors import ReleaseNotesError

TIMEOUT = 30


# Requests that read (and PUT/DELETE, which give the same result twice) are retried when the
# connection drops or the service has a passing problem. A POST or PATCH whose answer was lost is
# not sent again: it may have worked, and sending it twice could, say, add a second comment.
# Connections that fail before anything is sent are retried for every method.
RETRY = Retry(
    total=4,
    connect=4,
    read=3,
    status=3,
    other=0,
    backoff_factor=1,  # waits 0s, 2s, 4s... between tries
    backoff_max=20,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}),
    respect_retry_after_header=True,
    raise_on_status=False,  # out of tries: return the last answer, so its error message is shown
)


class ApiSession(requests.Session):
    """A requests session that retries passing failures (see RETRY) and turns a failure that
    is left into a ReleaseNotesError, so the run stops cleanly and the alert channel is told."""

    def __init__(self, service: str, retry: Retry = RETRY):
        super().__init__()
        self.service = service
        adapter = HTTPAdapter(max_retries=retry)
        self.mount("https://", adapter)
        self.mount("http://", adapter)

    def request(self, method, url, *args, **kwargs):
        try:
            return super().request(method, url, *args, **kwargs)
        except requests.RequestException as e:
            detail = " ".join(str(e).split())
            detail = detail if len(detail) <= 200 else detail[:199] + "…"
            raise ReleaseNotesError(
                f"Could not reach {self.service} ({type(e).__name__} on {method} after retrying): "
                f"{detail}. It was probably a passing network problem: re-run the failed job."
            ) from None
