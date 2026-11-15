"""FakeBackend for tests: returns queued responses and records every call."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from thejudge.llm.base import LLMBackend, LLMError, LLMResult


class FakeBackend(LLMBackend):
    name = "fake"

    def __init__(self, responses: list[dict[str, Any] | Exception]):
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete_json(self, *, system, prompt, schema, workdir: Path, images=None) -> LLMResult:
        self.calls.append({"system": system, "prompt": prompt, "schema": schema, "workdir": workdir})
        if not self.responses:
            raise LLMError("FakeBackend has no responses left")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMResult(data=item, backend=self.name, model="fake")
