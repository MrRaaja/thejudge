"""Per-job structured log: JSON lines in <job>/job.log, mirrored to stderr."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


class JobLog:
    def __init__(self, path: Path, echo: bool = True):
        self.path = path
        self.echo = echo
        path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, level: str, step: str, msg: str, **fields) -> None:
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "level": level,
               "step": step, "msg": msg, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        if self.echo:
            extra = " ".join(f"{k}={v}" for k, v in fields.items())
            print(f"[{rec['ts'][11:19]}] {level:<5} {step:<10} {msg} {extra}".rstrip(), file=sys.stderr)

    def info(self, step: str, msg: str, **fields) -> None:
        self.log("info", step, msg, **fields)

    def warn(self, step: str, msg: str, **fields) -> None:
        self.log("warn", step, msg, **fields)

    def error(self, step: str, msg: str, **fields) -> None:
        self.log("error", step, msg, **fields)
