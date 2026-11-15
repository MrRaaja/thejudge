"""Call any LLMBackend for a pydantic model, retrying once with the validation error."""
from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from thejudge.llm.base import LLMBackend, LLMError, LLMResult

M = TypeVar("M", bound=BaseModel)


class InvalidLLMOutput(LLMError):
    def __init__(self, message: str, last_data: dict | None):
        super().__init__(message)
        self.last_data = last_data


def inline_refs(schema: dict) -> dict:
    """Replace $ref/$defs with inline copies; some structured-output validators skip refs."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node and node["$ref"].startswith("#/$defs/"):
                target = walk(defs[node["$ref"].split("/")[-1]])
                return {**target, **{k: walk(v) for k, v in node.items() if k != "$ref"}}
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


def call_validated(
    backend: LLMBackend,
    model_cls: type[M],
    *,
    system: str,
    prompt: str,
    workdir: Path,
    images: list[Path] | None = None,
    retries: int = 1,
) -> tuple[M, LLMResult]:
    schema = inline_refs(model_cls.model_json_schema())
    current_prompt = prompt
    last_error = ""
    last_data: dict | None = None
    for _attempt in range(retries + 1):
        result = backend.complete_json(
            system=system, prompt=current_prompt, schema=schema, workdir=workdir, images=images
        )
        last_data = result.data
        try:
            return model_cls.model_validate(result.data), result
        except ValidationError as exc:
            last_error = str(exc)
            current_prompt = (
                f"{prompt}\n\n<previous_attempt_error>\nYour previous JSON failed validation:\n"
                f"{last_error}\nPrevious JSON:\n{json.dumps(result.data, ensure_ascii=False)[:4000]}\n"
                "Return corrected JSON that matches the schema exactly.\n</previous_attempt_error>"
            )
    raise InvalidLLMOutput(f"invalid after {retries + 1} attempts: {last_error[:500]}", last_data)
