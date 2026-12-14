"""Errors shared by the AI matching clients."""

from __future__ import annotations


class AIServiceError(Exception):
    """The AI service could not give an answer. Callers fall back to rules."""
