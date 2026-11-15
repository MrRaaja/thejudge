"""Phase 0 proof: watch-skill processes a local video; Whisper and OCR benchmarks.

  uv run python scripts/prove_perception.py <video> [--models small,ivrit-ai/whisper-large-v3-turbo-ct2]

1. Full watch-skill run (frames + RapidOCR + transcript) with the first model.
2. Transcript-only timing for each extra model (for the Hebrew decision).
3. OCR comparison per frame: RapidOCR (watch-skill) vs tesseract heb+eng.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from thejudge.perception.base import guess_language  # noqa: E402
from thejudge.perception.watchskill import WatchSkillBackend  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--models", default="small")
    ap.add_argument("--max-frames", type=int, default=16)
    args = ap.parse_args()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    video = Path(args.video)
    work = Path(tempfile.mkdtemp(prefix="thejudge-perceive-"))

    backend = WatchSkillBackend(whisper_model=models[0], max_frames=args.max_frames)
    t = time.monotonic()
    p = backend.perceive(video, work / "full")
    full_s = time.monotonic() - t
    print(f"== full run ({models[0]}): {full_s:.1f}s for {p.duration_seconds}s of video")
    print(f"   transcript_source={p.transcript_source} language={p.language} segments={len(p.segments)} "
          f"frames={len(p.frames)} notes={p.notes}")
    print("   transcript head:\n     " + p.transcript_text()[:600].replace("\n", "\n     "))

    print("\n== OCR per frame (RapidOCR | tesseract heb+eng)")
    for f in p.frames[:8]:
        rapid = f.ocr.replace("\n", " / ")[:110]
        tess = f.ocr_extra.replace("\n", " / ")[:110]
        print(f"   t={f.timestamp:6.1f}s  rapid[{guess_language(f.ocr) or '-'}]: {rapid!r}")
        print(f"             tess[{guess_language(f.ocr_extra) or '-'}]: {tess!r}")

    for model in models[1:]:
        b = WatchSkillBackend(whisper_model=model, max_frames=1, tesseract_langs="")
        t = time.monotonic()
        data = b._run(video, work / "bench", model, transcript_only=True, tag=model.replace("/", "_"))
        dt = time.monotonic() - t
        text = " ".join(s["text"] for s in data["segments"])
        print(f"\n== transcript-only {model}: {dt:.1f}s source={data['transcript_source']} "
              f"lang={guess_language(text)}\n   {text[:500]}")

    print(f"\nwork dir kept for inspection: {work}  (rm -rf when done)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
