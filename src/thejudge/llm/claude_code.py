"""ClaudeCodeBackend: headless `claude -p` under the user's subscription login.

Security model (video text is hostile input):
- ``--tools ""``: no tools at all. With images, only ``Read``.
- ``--restricted``: no code-running tools, file tools confined to the cwd, user,
  project and local settings files (hooks, permissions) ignored.
- ``--strict-mcp-config`` with no ``--mcp-config``: no MCP servers.
- ``--system-prompt`` replaces Claude Code's default agent prompt.
- ``--no-session-persistence``: nothing saved, nothing resumable.
- cwd is the per-job directory; the prompt goes in on stdin, never argv.
- The child gets a minimal environment, not the worker's full one.

Flags checked against `claude --help` (Claude Code 2.1.325, 2026-11-14).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from thejudge.config import secret
from thejudge.llm.base import LLMBackend, LLMError, LLMRateLimited, LLMResult

_RATE_LIMIT_RE = re.compile(
    r"rate.?limit|usage limit|limit reached|too many requests|\b429\b|overloaded|quota",
    re.IGNORECASE,
)
# Variables the child process needs; everything else in the worker's env is dropped.
_PASS_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "XDG_CONFIG_HOME")


def build_command(
    binary: str, model: str, system: str, schema: dict[str, Any], allow_read: bool
) -> list[str]:
    return [
        binary,
        "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema, separators=(",", ":")),
        "--tools", "Read" if allow_read else "",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--model", model,
        "--system-prompt", system,
    ]


def child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _PASS_ENV if k in os.environ}
    token = secret("CLAUDE_CODE_OAUTH_TOKEN")
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


def parse_envelope(stdout: str) -> dict[str, Any]:
    """`--output-format json` prints one JSON object; tolerate leading noise lines."""
    stdout = stdout.strip()
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        start = stdout.find("{")
        if start == -1:
            raise LLMError(f"claude printed no JSON: {stdout[:300]!r}") from None
        try:
            return json.loads(stdout[start:])
        except json.JSONDecodeError as exc:
            raise LLMError(f"claude printed invalid JSON: {exc}") from None


def extract_data(envelope: dict[str, Any]) -> dict[str, Any]:
    """Pull the structured object out of the envelope.

    With --json-schema, Claude Code puts the validated object in
    ``structured_output``; fall back to parsing ``result`` as JSON.
    """
    structured = envelope.get("structured_output")
    if isinstance(structured, dict):
        return structured
    result = envelope.get("result")
    if isinstance(result, str):
        text = result.strip()
        fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
        if fence:
            text = fence.group(1)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError(f"result is not JSON: {exc}; head={text[:200]!r}") from None
        if isinstance(data, dict):
            return data
    raise LLMError("envelope has neither structured_output nor a JSON result")


class ClaudeCodeBackend(LLMBackend):
    name = "claude_code"

    def __init__(self, binary: str = "claude", model: str = "sonnet", timeout_seconds: int = 600):
        resolved = shutil.which(binary) or str(Path.home() / ".local" / "bin" / binary)
        self.binary = resolved
        self.model = model
        self.timeout_seconds = timeout_seconds

    def complete_json(self, *, system, prompt, schema, workdir: Path, images=None) -> LLMResult:
        workdir = Path(workdir).resolve()
        workdir.mkdir(parents=True, exist_ok=True)
        for img in images or []:
            if workdir not in Path(img).resolve().parents:
                raise ValueError(f"image {img} is outside the job dir {workdir}")
        cmd = build_command(self.binary, self.model, system, schema, allow_read=bool(images))
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=workdir,
                env=child_env(),
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            raise LLMError(f"claude timed out after {self.timeout_seconds}s") from None
        duration = time.monotonic() - started

        combined = f"{proc.stdout}\n{proc.stderr}"
        try:
            envelope = parse_envelope(proc.stdout)
        except LLMError:
            if _RATE_LIMIT_RE.search(combined):
                raise LLMRateLimited(combined.strip()[:500]) from None
            raise LLMError(
                f"claude exited {proc.returncode}: {proc.stderr.strip()[:500] or proc.stdout[:500]}"
            ) from None

        if envelope.get("is_error") or proc.returncode != 0:
            message = str(envelope.get("result") or envelope.get("subtype") or proc.stderr)[:500]
            if _RATE_LIMIT_RE.search(message) or _RATE_LIMIT_RE.search(proc.stderr):
                raise LLMRateLimited(message)
            raise LLMError(f"claude reported an error: {message}")

        return LLMResult(
            data=extract_data(envelope),
            backend=self.name,
            model=self.model,
            raw={k: v for k, v in envelope.items() if k not in ("result", "structured_output")},
            duration_seconds=duration,
            cost_usd=envelope.get("total_cost_usd"),
        )
