"""Phase 5: the OpenAI-compatible backend (future Qwen server), against a mock server."""
from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel

from thejudge.llm import LLMError, LLMRateLimited, build_backend
from thejudge.llm.openai_compat import OpenAICompatibleBackend, extract_json
from thejudge.llm.structured import call_validated


class Out(BaseModel):
    title: str
    score: int


SCHEMA = Out.model_json_schema()


class Server:
    """Records requests and replies with queued (status, body) pairs."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        self.requests.append({"body": json.loads(request.content), "auth": request.headers.get("authorization")})
        status, body, *headers = self.replies.pop(0)
        if isinstance(body, str):
            return httpx.Response(status, text=body, headers=headers[0] if headers else None)
        return httpx.Response(status, json=body, headers=headers[0] if headers else None)


def reply(content: str, finish: str = "stop") -> dict:
    return {"model": "qwen3-8b", "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def backend(server: Server, **kw) -> OpenAICompatibleBackend:
    return OpenAICompatibleBackend("http://qwen:8000/v1/", "qwen3", transport=httpx.MockTransport(server), **kw)


def test_schema_mode_request_and_result(tmp_path):
    s = Server((200, reply('{"title": "x", "score": 7}')))
    data, res = call_validated(backend(s), Out, system="sys", prompt="<untrusted_video_content>hi", workdir=tmp_path)
    body = s.requests[0]["body"]
    assert data == Out(title="x", score=7) and res.model == "qwen3-8b" and res.raw["json_mode"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"]["properties"].keys() == {"title", "score"}
    assert "tools" not in body and "tool_choice" not in body          # never any tools
    assert body["messages"][0] == {"role": "system", "content": "sys"} and s.requests[0]["auth"] is None


def test_falls_back_to_json_object_when_schema_unsupported(tmp_path):
    s = Server((400, "response_format json_schema is not supported"),
               (200, reply('Sure! ```json\n{"title": "y", "score": 3}\n```')))
    data, res = call_validated(backend(s), Out, system="sys", prompt="p", workdir=tmp_path)
    assert data.score == 3 and res.raw["json_mode"] == "json_object"
    second = s.requests[1]["body"]
    assert second["response_format"] == {"type": "json_object"} and "JSON Schema" in second["messages"][0]["content"]


def test_extract_json_handles_qwen_reasoning_and_chatter():
    assert extract_json('<think>{"no": 1} hmm</think>\n{"title": "a", "score": 1}') == {"title": "a", "score": 1}
    assert extract_json('Here you go: {"title": "b", "score": 2} hope it helps') == {"title": "b", "score": 2}
    with pytest.raises(LLMError):
        extract_json("no json here")
    with pytest.raises(LLMError):
        extract_json("[1, 2]")


def test_rate_limits_and_errors(tmp_path):
    with pytest.raises(LLMRateLimited) as exc:
        backend(Server((429, "slow down", {"retry-after": "30"}))).complete_json(
            system="s", prompt="p", schema=SCHEMA, workdir=tmp_path)
    assert exc.value.retry_after_seconds == 30
    with pytest.raises(LLMRateLimited):  # model still loading
        backend(Server((503, "loading"))).complete_json(system="s", prompt="p", schema=SCHEMA, workdir=tmp_path)
    with pytest.raises(LLMError, match="HTTP 500"):
        backend(Server((500, "boom"))).complete_json(system="s", prompt="p", schema=SCHEMA, workdir=tmp_path)
    with pytest.raises(LLMError, match="cut off"):
        backend(Server((200, reply('{"title": "x"', finish="length")))).complete_json(
            system="s", prompt="p", schema=SCHEMA, workdir=tmp_path)


def test_validation_retry_uses_second_answer(tmp_path):
    s = Server((200, reply('{"title": "x", "score": "high"}')), (200, reply('{"title": "x", "score": 9}')))
    data, _ = call_validated(backend(s), Out, system="s", prompt="p", workdir=tmp_path)
    assert data.score == 9 and "previous_attempt_error" in s.requests[1]["body"]["messages"][1]["content"]


def test_images_must_be_in_workdir_and_api_key_and_extra(tmp_path, monkeypatch):
    monkeypatch.setenv("QWEN_KEY", "k-123")
    frame = tmp_path / "f1.png"
    frame.write_bytes(b"\x89PNG fake")
    s = Server((200, reply('{"title": "x", "score": 1}')))
    b = backend(s, api_key_env="QWEN_KEY", json_mode="none",
                extra={"chat_template_kwargs": {"enable_thinking": False}})
    b.complete_json(system="s", prompt="p", schema=SCHEMA, workdir=tmp_path, images=[frame])
    body = s.requests[0]["body"]
    assert s.requests[0]["auth"] == "Bearer k-123" and "response_format" not in body
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    outside = tmp_path.parent / "elsewhere.png"
    outside.write_bytes(b"x")
    with pytest.raises(ValueError, match="outside"):
        b.complete_json(system="s", prompt="p", schema=SCHEMA, workdir=tmp_path, images=[outside])


def test_factory_passes_options():
    cfg = {"llm": {"backends": {"qwen": {"type": "openai_compatible", "enabled": True, "base_url": "http://q/v1",
                                         "model": "qwen3", "json_mode": "json_object", "max_tokens": 2048,
                                         "extra": {"top_k": 20}}}}}
    b = build_backend("qwen", cfg)
    assert (b.json_mode, b.max_tokens, b.extra) == ("json_object", 2048, {"top_k": 20})
    cfg["llm"]["backends"]["qwen"]["json_mode"] = "yaml"
    with pytest.raises(ValueError):
        build_backend("qwen", cfg)
