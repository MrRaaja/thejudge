"""The LLMBackend interface every pipeline step talks to.

A backend takes a system prompt, a user prompt and a JSON Schema, and returns a
parsed JSON object. Validation against a pydantic model and the one retry live in
``structured.py`` so every backend gets them for free.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class LLMError(RuntimeError):
    """The call failed (process error, HTTP error, unparseable output)."""


class LLMRateLimited(LLMError):
    """The backend refused because of a usage or rate limit. Retry later, with backoff."""

    def __init__(self, message: str, retry_after_seconds: float | None = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


@dataclass
class LLMResult:
    data: dict[str, Any]
    backend: str
    model: str
    raw: dict[str, Any] = field(default_factory=dict)  # backend's own envelope, for logs
    duration_seconds: float = 0.0
    cost_usd: float | None = None


class LLMBackend(ABC):
    name: str = "base"

    @abstractmethod
    def complete_json(
        self,
        *,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        workdir: Path,
        images: list[Path] | None = None,
    ) -> LLMResult:
        """Return an object matching ``schema``.

        ``workdir`` is an isolated per-job directory; a backend that runs a local
        agent must run it there. ``images`` must already be inside ``workdir``.
        """
