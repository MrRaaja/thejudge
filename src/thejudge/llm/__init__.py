"""LLM backends and the factory that picks one per pipeline step from config."""
from __future__ import annotations

from typing import Any

from thejudge.llm.base import LLMBackend, LLMError, LLMRateLimited, LLMResult

__all__ = ["LLMBackend", "LLMError", "LLMRateLimited", "LLMResult", "backend_for_step", "build_backend"]


def build_backend(name: str, cfg: dict[str, Any]) -> LLMBackend:
    backends = cfg.get("llm", {}).get("backends", {})
    if name not in backends:
        raise KeyError(f"no [llm.backends.{name}] in config")
    spec = backends[name]
    kind = spec.get("type")
    if kind == "claude_code":
        from thejudge.llm.claude_code import ClaudeCodeBackend

        return ClaudeCodeBackend(
            binary=spec.get("binary", "claude"),
            model=spec.get("model", "sonnet"),
            timeout_seconds=int(spec.get("timeout_seconds", 600)),
        )
    if kind == "openai_compatible":
        if not spec.get("enabled", False):
            raise RuntimeError(f"backend {name!r} is disabled; set enabled = true in config")
        from thejudge.llm.openai_compat import OpenAICompatibleBackend

        return OpenAICompatibleBackend(
            base_url=spec["base_url"],
            model=spec["model"],
            api_key_env=spec.get("api_key_env", ""),
            timeout_seconds=int(spec.get("timeout_seconds", 300)),
            json_mode=spec.get("json_mode", "json_schema"),
            temperature=float(spec.get("temperature", 0.2)),
            max_tokens=spec.get("max_tokens") or None,
            extra=spec.get("extra") or {},
        )
    raise ValueError(f"unknown backend type {kind!r} for {name!r}")


def backend_for_step(step: str, cfg: dict[str, Any]) -> LLMBackend:
    llm = cfg.get("llm", {})
    name = llm.get("steps", {}).get(step, llm.get("default", "claude"))
    return build_backend(name, cfg)
