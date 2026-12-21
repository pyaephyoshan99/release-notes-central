"""The Claude API client that matches pull requests to Asana tasks."""

from __future__ import annotations

import json

from ..ai.prompts import (
    MATCH_INSTRUCTIONS,
    MATCH_SCHEMA,
    PARTS_INSTRUCTIONS,
    PARTS_SCHEMA,
    match_prompt,
    parse_matches,
    parts_prompt,
)
from ..errors import ReleaseNotesError
from ..links import clean_label
from ..models import AiMatch, Candidate, PrClues

AI_MODEL = "claude-opus-5-5"


class ClaudeMatcher:
    """Asks Claude which candidate task each pull request implements: one request per run."""

    def __init__(self, api_key: str, model: str = AI_MODEL):
        import anthropic  # Only needed when AI matching is on.

        self.anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model

    def match(self, prs: list[PrClues], candidates: list[Candidate]) -> list[AiMatch]:
        data = self._ask(MATCH_INSTRUCTIONS, match_prompt(prs, candidates), MATCH_SCHEMA, "medium")
        try:
            return parse_matches(data)
        except (ValueError, KeyError, TypeError) as e:
            raise ReleaseNotesError(f"AI matching: could not read the answer ({e}).") from None

    def parts(self, prs: list[PrClues]) -> dict[int, str]:
        """Which part of the product each pull request changes: {number: "Frontend"...}."""
        data = self._ask(PARTS_INSTRUCTIONS, parts_prompt(prs), PARTS_SCHEMA, "low", max_tokens=4000)
        try:
            return {int(p["pr_number"]): clean_label(p.get("part")) for p in data.get("parts", [])}
        except (ValueError, KeyError, TypeError) as e:
            raise ReleaseNotesError(f"AI matching: could not read the answer ({e}).") from None

    def _ask(self, system: str, prompt: str, schema: dict, effort: str, max_tokens: int = 16000) -> dict:
        a = self.anthropic
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": schema},
                },
                # If the model declines, retry on Anthropic's recommended fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except a.AuthenticationError:
            raise ReleaseNotesError("AI matching: the Anthropic API key is wrong or revoked.") from None
        except a.RateLimitError:
            raise ReleaseNotesError("AI matching: still rate limited after retries.") from None
        except a.APIStatusError as e:
            raise ReleaseNotesError(f"AI matching: Anthropic API error {e.status_code}: {e.message}") from None
        except a.APIConnectionError:
            raise ReleaseNotesError("AI matching: could not reach the Anthropic API.") from None
        if response.stop_reason == "refusal":
            raise ReleaseNotesError("AI matching: the model declined the request.")
        if response.stop_reason == "max_tokens":
            raise ReleaseNotesError("AI matching: the answer was cut off (too many pull requests).")
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except ValueError as e:
            raise ReleaseNotesError(f"AI matching: could not read the answer ({e}).") from None
