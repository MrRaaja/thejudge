"""Phase 0 proof: yt-dlp downloads a Reel (no cookies first, then with cookies if given).

Run on the server:  uv run python scripts/prove_fetch.py <url> [cookies.txt]
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from thejudge.fetch import FetchError, fetch  # noqa: E402


def attempt(url: str, cookies: Path | None) -> bool:
    out = Path(tempfile.mkdtemp(prefix="thejudge-fetch-"))
    label = "with cookies" if cookies else "no cookies"
    t = time.monotonic()
    try:
        f = fetch(url, out, cookies=cookies)
    except FetchError as exc:
        print(f"[{label}] FAIL status={exc.status} after {time.monotonic() - t:.1f}s\n  {exc}")
        return False
    size = f.video.stat().st_size / 1e6
    print(f"[{label}] PASS {time.monotonic() - t:.1f}s  {f.video} ({size:.1f} MB)")
    print(f"  extractor={f.extractor} uploader={f.uploader!r} date={f.upload_date} duration={f.duration}")
    print(f"  title={f.title[:80]!r}")
    print(f"  description={f.description[:160]!r}")
    print(f"  hashtags={f.hashtags[:10]}")
    return True


def main() -> int:
    url = sys.argv[1]
    cookies = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    ok = attempt(url, None)
    if cookies:
        ok = attempt(url, cookies) or ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
