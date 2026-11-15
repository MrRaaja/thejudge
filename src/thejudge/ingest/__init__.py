"""URL normalization and dedupe keys.

Every URL gets a canonical form (what we fetch and show) and a dedupe key (what we
compare). The same Reel shared as /reel/, /reels/, /p/ or with ?igsh=... tracking
gets the same key.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query parameters that never change which video a URL points at.
TRACKING_PARAMS = {
    "igsh", "igshid", "mdxt", "fbclid", "gclid", "si", "feature", "share", "app",
    "is_from_webapp", "sender_device", "sender_web_id", "_r", "_t", "ref", "ref_src",
    "s", "t_", "pp", "embeds_referring_euri", "source_ve_path",
}
_URL_RE = re.compile(r"https?://[^\s<>\"'‎‏]+", re.IGNORECASE)


@dataclass(frozen=True)
class NormalizedURL:
    canonical: str
    key: str        # e.g. "instagram:DfmYSWGidmz"
    platform: str   # instagram | youtube | tiktok | other


class InvalidURL(ValueError):
    pass


def _host(netloc: str) -> str:
    host = netloc.lower().split("@")[-1].split(":")[0]
    for prefix in ("www.", "m.", "mobile."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


def normalize(url: str) -> NormalizedURL:
    url = url.strip().strip("<>").rstrip(".,;)]")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    parts = urlsplit(url)
    host = _host(parts.netloc)
    if not host or "." not in host:
        raise InvalidURL(f"not a URL: {url!r}")
    path = re.sub(r"/{2,}", "/", parts.path)
    segs = [s for s in path.split("/") if s]
    query = dict(parse_qsl(parts.query, keep_blank_values=False))

    # Instagram: /reel/ID, /reels/ID, /p/ID, /tv/ID, /<user>/reel/ID
    if host in ("instagram.com", "instagr.am"):
        for i, seg in enumerate(segs[:-1]):
            if seg in ("reel", "reels", "p", "tv"):
                vid = segs[i + 1]
                return NormalizedURL(f"https://www.instagram.com/reel/{vid}/", f"instagram:{vid}", "instagram")
        raise InvalidURL(f"Instagram URL without a post id: {url!r}")

    # YouTube: watch?v=, youtu.be/ID, /shorts/ID, /embed/ID, /live/ID
    if host in ("youtube.com", "youtu.be", "music.youtube.com", "youtube-nocookie.com"):
        vid = None
        if host == "youtu.be" and segs:
            vid = segs[0]
        elif segs and segs[0] in ("shorts", "embed", "live", "v") and len(segs) > 1:
            vid = segs[1]
        elif query.get("v"):
            vid = query["v"]
        if vid and re.fullmatch(r"[A-Za-z0-9_-]{6,20}", vid):
            return NormalizedURL(f"https://www.youtube.com/watch?v={vid}", f"youtube:{vid}", "youtube")
        raise InvalidURL(f"YouTube URL without a video id: {url!r}")

    # TikTok: /@user/video/ID; short links vm./vt.tiktok.com/CODE need a redirect to resolve.
    if host.endswith("tiktok.com"):
        if "video" in segs:
            i = segs.index("video")
            if i + 1 < len(segs) and segs[i + 1].isdigit():
                vid = segs[i + 1]
                user = segs[i - 1] if i > 0 and segs[i - 1].startswith("@") else "@_"
                return NormalizedURL(f"https://www.tiktok.com/{user}/video/{vid}", f"tiktok:{vid}", "tiktok")
        if host in ("vm.tiktok.com", "vt.tiktok.com") and segs:
            return NormalizedURL(f"https://{host}/{segs[0]}/", f"tiktok-short:{segs[0]}", "tiktok")

    # Anything else: drop tracking params and fragments, keep the rest.
    clean_q = sorted((k, v) for k, v in query.items()
                     if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_"))
    canonical = urlunsplit(("https", host, path.rstrip("/") or "/", urlencode(clean_q), ""))
    return NormalizedURL(canonical, f"url:{canonical}", "other")


def extract_urls(text: str) -> list[str]:
    """All http(s) URLs in free text, in order, trailing punctuation trimmed."""
    return [m.group(0).rstrip(".,;:!?)]}…") for m in _URL_RE.finditer(text)]


VIDEO_PLATFORMS = ("instagram", "youtube", "tiktok")


def is_video_url(url: str) -> bool:
    try:
        return normalize(url).platform in VIDEO_PLATFORMS
    except InvalidURL:
        return False
