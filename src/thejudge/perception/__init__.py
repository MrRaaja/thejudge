"""Perception backends and the primary-then-fallback runner."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from thejudge.perception.base import Perception, PerceptionBackend, PerceptionError


def build_perception(name: str, cfg: dict[str, Any]) -> PerceptionBackend:
    p = cfg.get("perception", {})
    if name == "watchskill":
        from thejudge.perception.watchskill import WatchSkillBackend

        return WatchSkillBackend(
            whisper_model=p.get("whisper_model", "small"),
            whisper_model_hebrew=p.get("whisper_model_hebrew", ""),
            max_frames=int(p.get("max_frames", 24)),
            tesseract_langs=p.get("tesseract_langs", "heb+eng"),
        )
    if name == "direct":
        from thejudge.perception.direct import DirectBackend

        return DirectBackend(
            whisper_model=p.get("whisper_model", "small"),
            max_frames=int(p.get("max_frames", 24)),
            tesseract_langs=p.get("tesseract_langs", "heb+eng"),
        )
    raise ValueError(f"unknown perception backend {name!r}")


def perceive(video: Path, workdir: Path, cfg: dict[str, Any]) -> Perception:
    p = cfg.get("perception", {})
    primary = build_perception(p.get("backend", "watchskill"), cfg)
    try:
        return primary.perceive(video, workdir / primary.name)
    except PerceptionError as exc:
        fallback_name = p.get("fallback")
        if not fallback_name or fallback_name == primary.name:
            raise
        result = build_perception(fallback_name, cfg).perceive(video, workdir / fallback_name)
        result.notes.insert(0, f"{primary.name} failed, used {fallback_name}: {exc}")
        return result


__all__ = ["Perception", "PerceptionBackend", "PerceptionError", "build_perception", "perceive"]
