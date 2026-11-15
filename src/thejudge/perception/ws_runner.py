"""Run watch-skill on a LOCAL file and dump its result as JSON.

Executed as a subprocess (``python -m thejudge.perception.ws_runner``) so a
Whisper/ONNX crash or memory spike cannot take down the worker, and the model
memory is released when the run ends.

Only watch-skill's Python API is used here, never its MCP server; no model
provider is configured for it and cloud STT stays off.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("out_json")
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--whisper-model", default=None)
    ap.add_argument("--max-frames", type=int, default=24)
    ap.add_argument("--transcript-only", action="store_true")
    args = ap.parse_args()

    from watch_skill.errors import WatchSkillError
    from watch_skill.watch import watch

    try:
        result = watch(
            str(Path(args.video).resolve()),
            max_frames=args.max_frames,
            transcript_only=args.transcript_only,
            allow_local_whisper=True,
            allow_cloud_stt=False,
            whisper_model=args.whisper_model,
            out_dir=Path(args.work_dir),
            use_cache=False,
        )
    except WatchSkillError as exc:
        json.dump({"error": exc.to_dict()}, sys.stdout)
        return 2

    frames = []
    if result.perception is not None:
        for f in result.perception.frames:
            frames.append({
                "timestamp": f.timestamp_seconds,
                "path": str(f.path),
                "ocr": f.ocr_text,
            })
    out = {
        "transcript_source": result.transcript.source,
        "segments": [{"start": s.start, "end": s.end, "text": s.text} for s in result.transcript.segments],
        "frames": frames,
        "duration_seconds": result.metadata.duration_seconds if result.metadata else None,
    }
    Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
