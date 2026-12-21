"""The error the bot reports (and alerts about) instead of crashing."""

from __future__ import annotations


class ReleaseNotesError(Exception):
    """A failure the run reports (and alerts about) instead of crashing with a traceback."""
