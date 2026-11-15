"""DirectBackend: fallback when watch-skill fails. ffmpeg -> faster-whisper -> tesseract.

Deliberately plain: uniform frame sampling instead of scene detection.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from thejudge.perception import tesseract
from thejudge.perception.base import (
    FrameText, Perception, PerceptionBackend, PerceptionError, Segment, guess_language,
)


def _duration(video: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)],
        capture_output=True, text=True, timeout=60,
    )
    try:
        return float(json.loads(proc.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError):
        raise PerceptionError(f"ffprobe could not read {video.name}") from None


class DirectBackend(PerceptionBackend):
    name = "direct"

    def __init__(self, whisper_model: str = "small", max_frames: int = 24, tesseract_langs: str = "heb+eng"):
        self.whisper_model = whisper_model
        self.max_frames = max_frames
        self.tesseract_langs = tesseract_langs

    def perceive(self, video: Path, workdir: Path) -> Perception:
        workdir.mkdir(parents=True, exist_ok=True)
        duration = _duration(video)
        notes: list[str] = []

        # Audio -> 16 kHz mono WAV -> faster-whisper with language auto-detect.
        wav = workdir / "audio.wav"
        segments: list[Segment] = []
        language = None
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)],
            capture_output=True, text=True, timeout=600,
        )
        if proc.returncode == 0 and wav.exists():
            from faster_whisper import WhisperModel

            model = WhisperModel(self.whisper_model, device="cpu", compute_type="int8")
            segs, info = model.transcribe(str(wav), language=None, vad_filter=True)
            segments = [Segment(start=s.start, end=s.end, text=s.text) for s in segs]
            language = info.language
        else:
            notes.append("no audio track or ffmpeg audio extraction failed")

        # Uniform frames, one every duration/max_frames seconds.
        frames_dir = workdir / "frames"
        frames_dir.mkdir(exist_ok=True)
        step = max(duration / self.max_frames, 1.0)
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vf", f"fps=1/{step:.3f},scale=960:-2",
             str(frames_dir / "f_%03d.jpg")],
            capture_output=True, text=True, timeout=600,
        )
        frames = []
        for i, path in enumerate(sorted(frames_dir.glob("f_*.jpg"))):
            text = tesseract.ocr_image(path, self.tesseract_langs)
            frames.append(FrameText(timestamp=round(i * step, 2), path=str(path), ocr=text))

        return Perception(
            backend=self.name,
            transcript_source=f"whisper-local ({self.whisper_model})" if segments else "none",
            language=language or guess_language(" ".join(s.text for s in segments)),
            segments=segments, frames=frames, duration_seconds=duration, notes=notes,
        )
