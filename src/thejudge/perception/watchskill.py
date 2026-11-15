"""WatchSkillBackend: watch-skill (pinned 1.4.3) as the perception layer, on a local file.

watch-skill refuses cookies by design, so The Judge downloads the video itself
(``thejudge.fetch``) and hands watch-skill the file.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from thejudge.perception import tesseract
from thejudge.perception.base import (
    FrameText, Perception, PerceptionBackend, PerceptionError, Segment, guess_language,
)


def keep_extra_ocr(text: str) -> bool:
    """Keep the tesseract pass only for frames that really hold Hebrew.

    Phase 0 on a real English Reel: RapidOCR was cleaner on English, and tesseract
    heb+eng added stray Hebrew glyphs. On Hebrew, RapidOCR produces Latin garbage
    and tesseract is the only usable reading.
    """
    return guess_language(text) == "he"


class WatchSkillBackend(PerceptionBackend):
    name = "watchskill"

    def __init__(self, whisper_model: str = "small", whisper_model_hebrew: str = "",
                 max_frames: int = 24, tesseract_langs: str = "heb+eng", timeout_seconds: int = 1800):
        self.whisper_model = whisper_model
        self.whisper_model_hebrew = whisper_model_hebrew
        self.max_frames = max_frames
        self.tesseract_langs = tesseract_langs
        self.timeout_seconds = timeout_seconds

    def _run(self, video: Path, workdir: Path, model: str, transcript_only: bool, tag: str) -> dict:
        out_json = workdir / f"watchskill_{tag}.json"
        ws_dir = workdir / f"watchskill_{tag}"
        cmd = [
            sys.executable, "-m", "thejudge.perception.ws_runner", str(video), str(out_json),
            "--work-dir", str(ws_dir), "--whisper-model", model, "--max-frames", str(self.max_frames),
        ]
        if transcript_only:
            cmd.append("--transcript-only")
        env = dict(os.environ, WATCHSKILL_WHISPER_MODEL=model)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  timeout=self.timeout_seconds, env=env)
        except subprocess.TimeoutExpired:
            raise PerceptionError(f"watch-skill timed out after {self.timeout_seconds}s") from None
        (workdir / f"watchskill_{tag}.log").write_text(proc.stderr, encoding="utf-8")
        if proc.returncode != 0 or not out_json.exists():
            raise PerceptionError(f"watch-skill failed ({proc.returncode}): {proc.stdout[:400]} {proc.stderr[-400:]}")
        return json.loads(out_json.read_text(encoding="utf-8"))

    def perceive(self, video: Path, workdir: Path) -> Perception:
        workdir.mkdir(parents=True, exist_ok=True)
        data = self._run(video, workdir, self.whisper_model, transcript_only=False, tag="main")
        segments = [Segment(**s) for s in data["segments"]]
        language = guess_language(" ".join(s.text for s in segments))
        notes: list[str] = []
        source = data["transcript_source"]

        if (language == "he" and self.whisper_model_hebrew
                and self.whisper_model_hebrew != self.whisper_model
                and source.startswith("whisper")):
            try:
                he = self._run(video, workdir, self.whisper_model_hebrew, transcript_only=True, tag="he")
                segments = [Segment(**s) for s in he["segments"]]
                source = he["transcript_source"]
                notes.append(f"re-transcribed with Hebrew model {self.whisper_model_hebrew}")
            except PerceptionError as exc:
                notes.append(f"Hebrew re-transcription failed, kept {self.whisper_model}: {exc}")

        frames = []
        for f in data["frames"]:
            extra = tesseract.ocr_image(Path(f["path"]), self.tesseract_langs) if self.tesseract_langs else ""
            frames.append(FrameText(timestamp=f["timestamp"], path=f["path"], ocr=f["ocr"],
                                    ocr_extra=extra if keep_extra_ocr(extra) else ""))
        if self.tesseract_langs and not tesseract.available():
            notes.append("tesseract not installed: no Hebrew OCR pass")

        return Perception(
            backend=self.name, transcript_source=source, language=language, segments=segments,
            frames=frames, duration_seconds=data.get("duration_seconds"), notes=notes,
        )
