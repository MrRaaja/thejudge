"""OpenAICompatibleBackend: any /v1/chat/completions server (vLLM, llama.cpp, Ollama, LM Studio).

Meant for the future Qwen server, so cheap steps (extract, cleanup, tag) can leave the Claude
quota. Disabled unless `enabled = true` in `[llm.backends.<name>]`.

Safety: the request carries no tools at all, so whatever the hostile video text says, the model
can only answer with text. The same `<untrusted_video_content>` prompts are used as with Claude.

JSON handling, since servers differ:
- `json_mode = "json_schema"` (default) sends the schema as `response_format` (vLLM, llama.cpp
  and recent Ollama constrain decoding to it). If the server rejects that with HTTP 400, the call
  is retried once in `json_object` mode.
- `json_mode = "json_object"` asks for any JSON object and puts the schema in the system prompt.
- `json_mode = "none"` sends no response_format, only the schema in the system prompt.
The reply is cleaned before parsing: `<think>` blocks (Qwen3 reasoning), code fences and text
around the outermost JSON object are dropped. Schema validation and the single retry stay in
`structured.call_validated`, like for every backend.
"""
from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from thejudge.config import secret
from thejudge.llm.base import LLMBackend, LLMError, LLMRateLimited, LLMResult

JSON_MODES = ("json_schema", "json_object", "none")
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def extract_json(text: str) -> dict[str, Any]:
    """The JSON object in a model reply, tolerating reasoning blocks, fences and chatter."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise LLMError(f"no JSON object in reply: {text[:200]!r}") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"unparseable JSON in reply: {exc}") from None
    if not isinstance(data, dict):
        raise LLMError(f"reply is JSON but not an object: {type(data).__name__}")
    return data


class OpenAICompatibleBackend(LLMBackend):
    name = "openai_compatible"

    def __init__(self, base_url: str, model: str, api_key_env: str = "", timeout_seconds: int = 300,
                 json_mode: str = "json_schema", temperature: float = 0.2, max_tokens: int | None = None,
                 extra: dict[str, Any] | None = None, transport: httpx.BaseTransport | None = None):
        if json_mode not in JSON_MODES:
            raise ValueError(f"json_mode must be one of {JSON_MODES}, not {json_mode!r}")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = secret(api_key_env) if api_key_env else None
        self.timeout_seconds = timeout_seconds
        self.json_mode = json_mode
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.extra = extra or {}  # merged into the body, e.g. chat_template_kwargs for Qwen3
        self.transport = transport

    # ---- request building ------------------------------------------------------------------

    def _messages(self, system: str, prompt: str, schema: dict, mode: str, workdir: Path,
                  images: list[Path] | None) -> list[dict]:
        if mode != "json_schema":
            system = (f"{system}\n\nReply with one JSON object only, no prose, matching this JSON Schema:\n"
                      f"{json.dumps(schema, ensure_ascii=False)}")
        user: str | list[dict] = prompt
        if images:
            root = workdir.resolve()
            user = [{"type": "text", "text": prompt}]
            for img in images:
                path = Path(img).resolve()
                if root not in path.parents:
                    raise ValueError(f"image {img} is outside the job dir {workdir}")
                b64 = base64.b64encode(path.read_bytes()).decode()
                mime = MIME.get(path.suffix.lower(), "image/jpeg")
                user.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _body(self, messages: list[dict], schema: dict, mode: str) -> dict:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature,
                                "stream": False}
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        if mode == "json_schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        return {**body, **self.extra}

    def _post(self, body: dict) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            with httpx.Client(transport=self.transport, timeout=self.timeout_seconds) as client:
                return client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"{self.base_url}: {type(exc).__name__}: {exc}") from None

    # ---- the call --------------------------------------------------------------------------

    def complete_json(self, *, system, prompt, schema, workdir: Path, images=None) -> LLMResult:
        started = time.monotonic()
        mode = self.json_mode
        resp = self._post(self._body(self._messages(system, prompt, schema, mode, workdir, images), schema, mode))
        if resp.status_code == 400 and mode == "json_schema" and "response_format" in resp.text.lower():
            mode = "json_object"  # server does not support schema-constrained output
            resp = self._post(self._body(self._messages(system, prompt, schema, mode, workdir, images), schema, mode))
        if resp.status_code in (429, 503):
            retry = resp.headers.get("retry-after", "")
            raise LLMRateLimited(f"HTTP {resp.status_code} from {self.base_url}",
                                 float(retry) if retry.isdigit() else None)
        if resp.status_code >= 400:
            raise LLMError(f"HTTP {resp.status_code} from {self.base_url}: {resp.text[:300]}")
        try:
            payload = resp.json()
            choice = payload["choices"][0]
            text = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected response shape: {exc}") from None
        if choice.get("finish_reason") == "length":
            raise LLMError("reply was cut off (finish_reason=length); raise max_tokens")
        return LLMResult(
            data=extract_json(text),
            backend=self.name,
            model=payload.get("model", self.model),
            raw={"usage": payload.get("usage"), "json_mode": mode},
            duration_seconds=time.monotonic() - started,
        )
