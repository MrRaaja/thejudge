"""Extra OCR pass with tesseract, for Hebrew (RapidOCR in watch-skill has no Hebrew model)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_image(image: Path, langs: str = "heb+eng", timeout: int = 60) -> str:
    """Plain-text OCR of one image. Returns "" when tesseract is missing or fails."""
    if not available():
        return ""
    try:
        proc = subprocess.run(
            ["tesseract", str(image), "stdout", "-l", langs, "--psm", "11"],
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return ""
    if proc.returncode != 0:
        return ""
    lines = [ln.strip() for ln in proc.stdout.splitlines()]
    # psm 11 (sparse text) emits lots of 1-2 character noise; drop it.
    return "\n".join(ln for ln in lines if len(ln) > 2)
