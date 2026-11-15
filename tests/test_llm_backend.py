"""The LLMBackend interface, exercised with a fake backend and the Claude Code envelope parser."""
from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from thejudge.llm import build_backend, backend_for_step
from thejudge.llm.base import LLMRateLimited
from thejudge.llm.claude_code import ClaudeCodeBackend, build_command, extract_data, parse_envelope
from thejudge.llm.fake import FakeBackend
from thejudge.llm.structured import InvalidLLMOutput, call_validated


class Verdict(BaseModel):
    title: str
    score: int = Field(ge=1, le=10)


def test_valid_first_try(tmp_path):
    fake = FakeBackend([{"title": "x", "score": 7}])
    out, _ = call_validated(fake, Verdict, system="s", prompt="p", workdir=tmp_path)
    assert out.score == 7
    assert len(fake.calls) == 1
    assert fake.calls[0]["schema"]["properties"]["score"]["maximum"] == 10


def test_retry_once_with_validation_error(tmp_path):
    fake = FakeBackend([{"title": "x", "score": 42}, {"title": "x", "score": 9}])
    out, _ = call_validated(fake, Verdict, system="s", prompt="p", workdir=tmp_path)
    assert out.score == 9
    assert "failed validation" in fake.calls[1]["prompt"]


def test_gives_up_after_retry(tmp_path):
    fake = FakeBackend([{"score": 1}, {"score": 2}, {"title": "never reached", "score": 3}])
    with pytest.raises(InvalidLLMOutput):
        call_validated(fake, Verdict, system="s", prompt="p", workdir=tmp_path)
    assert len(fake.calls) == 2  # never loops


def test_rate_limit_propagates(tmp_path):
    fake = FakeBackend([LLMRateLimited("usage limit")])
    with pytest.raises(LLMRateLimited):
        call_validated(fake, Verdict, system="s", prompt="p", workdir=tmp_path)


def test_command_is_toolless_and_restricted():
    cmd = build_command("claude", "sonnet", "sys", {"type": "object"}, allow_read=False)
    i = cmd.index("--tools")
    assert cmd[i + 1] == ""
    for flag in ("-p", "--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in cmd
    assert "--mcp-config" not in cmd
    assert "--dangerously-skip-permissions" not in cmd
    with_read = build_command("claude", "sonnet", "sys", {}, allow_read=True)
    assert with_read[with_read.index("--tools") + 1] == "Read"


def test_envelope_parsing():
    env = parse_envelope('noise\n{"type":"result","is_error":false,"structured_output":{"a":1}}')
    assert extract_data(env) == {"a": 1}
    assert extract_data({"result": '```json\n{"b": 2}\n```'}) == {"b": 2}


def test_images_must_be_inside_workdir(tmp_path):
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"x")
    backend = ClaudeCodeBackend(binary="definitely-not-installed")
    with pytest.raises(ValueError):
        backend.complete_json(system="s", prompt="p", schema={}, workdir=tmp_path / "job", images=[outside])


def test_step_routing():
    cfg = {
        "llm": {
            "default": "claude",
            "backends": {
                "claude": {"type": "claude_code", "model": "sonnet"},
                "qwen": {"type": "openai_compatible", "enabled": False, "base_url": "http://x/v1", "model": "q"},
            },
            "steps": {"tag": "qwen"},
        }
    }
    assert backend_for_step("analyze", cfg).name == "claude_code"
    with pytest.raises(RuntimeError, match="disabled"):
        backend_for_step("tag", cfg)
    cfg["llm"]["backends"]["qwen"]["enabled"] = True
    assert build_backend("qwen", cfg).name == "openai_compatible"
