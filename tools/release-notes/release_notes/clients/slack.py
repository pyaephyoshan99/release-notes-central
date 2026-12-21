"""Slack: posting the release notes and alerts."""

from __future__ import annotations

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from ..errors import ReleaseNotesError


class Slack:
    """Posts messages; a failed post raises ReleaseNotesError with Slack's error code."""

    def __init__(self, token: str, client: WebClient | None = None):
        self.client = client or WebClient(token=token)

    def post(self, channel: str, text: str) -> str:
        """Post; return Slack's warning (such as "message_truncated"), or ""."""
        try:
            response = self.client.chat_postMessage(
                channel=channel, text=text, unfurl_links=False, unfurl_media=False
            )
        except SlackApiError as e:
            raise ReleaseNotesError(f"Slack error: {e.response.get('error')}") from None
        except OSError as e:  # no connection, timeout (urllib's URLError is an OSError)
            raise ReleaseNotesError(f"Could not reach Slack ({type(e).__name__}): {e}") from None
        return (response.get("warning") or "") if hasattr(response, "get") else ""


def send_alert(slack: Slack | None, channel: str, text: str) -> None:
    """Best effort: a failing alert must never hide the original error."""
    if slack is None or not channel:
        return
    try:
        slack.post(channel, f":warning: {text}")
    except ReleaseNotesError as e:
        print(f"Could not send the alert to Slack: {e}")
