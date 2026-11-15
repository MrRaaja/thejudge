"""PerceptionBackend: local video file -> transcript + frames + on-screen text."""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path


class PerceptionError(RuntimeError):
    pass


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class FrameText:
    timestamp: float
    path: str
    ocr: str = ""          # primary OCR (RapidOCR via watch-skill, or tesseract in DirectBackend)
    ocr_extra: str = ""    # extra tesseract heb+eng pass


@dataclass
class Perception:
    backend: str
    transcript_source: str
    language: str | None
    segments: list[Segment] = field(default_factory=list)
    frames: list[FrameText] = field(default_factory=list)
    duration_seconds: float | None = None
    notes: list[str] = field(default_factory=list)

    def transcript_text(self) -> str:
        return "\n".join(f"[{_mmss(s.start)}] {s.text.strip()}" for s in self.segments)

    def ocr_text(self) -> str:
        lines = []
        for f in self.frames:
            text = "\n".join(t for t in (f.ocr, f.ocr_extra) if t.strip())
            if text.strip():
                lines.append(f"[{_mmss(f.timestamp)}]\n{text.strip()}")
        return "\n\n".join(lines)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Perception:
        d = json.loads(path.read_text(encoding="utf-8"))
        d["segments"] = [Segment(**s) for s in d.get("segments", [])]
        d["frames"] = [FrameText(**f) for f in d.get("frames", [])]
        return cls(**d)


def _mmss(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def guess_language(text: str) -> str | None:
    """Cheap script-based guess; good enough to pick a Hebrew Whisper model."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    hebrew = sum(1 for c in letters if "֐" <= c <= "׿")
    return "he" if hebrew / len(letters) > 0.3 else "en"


class PerceptionBackend(ABC):
    name = "base"

    @abstractmethod
    def perceive(self, video: Path, workdir: Path) -> Perception:
        """``video`` is a local file. Write intermediate files under ``workdir``."""
