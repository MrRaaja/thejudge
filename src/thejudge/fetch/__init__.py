"""Download a video + metadata with yt-dlp (optionally with cookies).

The Judge fetches itself because watch-skill never passes cookies (by design), and
Instagram often needs them.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path


class FetchError(RuntimeError):
    def __init__(self, message: str, status: str = "failed"):
        super().__init__(message)
        self.status = status  # "failed" | "needs_cookies"


_LOGIN_RE = re.compile(
    r"login required|log in|sign in|cookies|rate-limit reached|requested content is not available"
    r"|private|empty media response|unable to extract.*instagram",
    re.IGNORECASE,
)


@dataclass
class Fetched:
    video: Path
    info_json: Path
    title: str = ""
    description: str = ""
    uploader: str = ""
    upload_date: str = ""
    duration: float | None = None
    webpage_url: str = ""
    extractor: str = ""
    hashtags: list[str] = field(default_factory=list)
    used_cookies: bool = False


def _ytdlp_cmd(url: str, out_dir: Path, cookies: Path | None, max_duration: int) -> list[str]:
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist", "--no-progress", "--restrict-filenames",
        "--write-info-json",
        # `<?` also passes videos whose duration is unknown.
        "--match-filter", f"duration <? {max_duration}",
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "-o", str(out_dir / "video.%(ext)s"),
    ]
    if cookies:
        cmd += ["--cookies", str(cookies)]
    return cmd + ["--", url]


def fetch(url: str, out_dir: Path, cookies: Path | None = None, max_duration: int = 900,
          timeout: int = 900) -> Fetched:
    out_dir.mkdir(parents=True, exist_ok=True)
    if cookies and not cookies.exists():
        cookies = None
    try:
        proc = subprocess.run(_ytdlp_cmd(url, out_dir, cookies, max_duration),
                              capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise FetchError(f"yt-dlp timed out after {timeout}s") from None
    (out_dir / "yt-dlp.log").write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")

    videos = [p for p in out_dir.glob("video.*") if p.suffix not in (".json", ".part")]
    infos = list(out_dir.glob("video*.info.json"))
    if proc.returncode != 0 or not videos or not infos:
        err = proc.stderr.strip()[-600:]
        if "instagram" in url.lower() and _LOGIN_RE.search(err) and not cookies:
            raise FetchError(f"Instagram wants a login: {err}", status="needs_cookies")
        raise FetchError(f"yt-dlp exited {proc.returncode}: {err}")

    info = json.loads(infos[0].read_text(encoding="utf-8"))
    description = info.get("description") or ""
    return Fetched(
        video=videos[0],
        info_json=infos[0],
        title=info.get("title") or "",
        description=description,
        uploader=info.get("uploader") or info.get("channel") or "",
        upload_date=info.get("upload_date") or "",
        duration=info.get("duration"),
        webpage_url=info.get("webpage_url") or url,
        extractor=info.get("extractor_key") or info.get("extractor") or "",
        hashtags=sorted(set(re.findall(r"#(\w+)", description))),
        used_cookies=cookies is not None,
    )
