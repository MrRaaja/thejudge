"""Parse a WhatsApp "Export chat" file (.txt, or the .zip with or without media).

Formats seen in the wild:
  Android, 24h:   14/11/2026, 13:45 - Me: https://...
  Android, 12h:   11/14/26, 1:45 PM - Me: https://...
  Hebrew locale:  14.11.2026, 13:45 - אני: https://...    (also לפנה״צ / אחה״צ)
  iPhone:         [14/11/2026, 13:45:12] Me: https://...   (often with a leading U+200E)
Lines without a timestamp continue the previous message.
Day/month order is detected from the whole file (a first number > 12 means day-first);
when nothing decides it, day-first is assumed.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from thejudge.ingest import InvalidURL, extract_urls, normalize

_MSG = re.compile(
    r"^[‎‏﻿\s]*\[?"
    r"(?P<date>\d{1,4}[./-]\d{1,2}[./-]\d{2,4}),?\s+"
    r"(?P<time>\d{1,2}[:.]\d{2}(?:[:.]\d{2})?)"
    r"(?:[\s  ]*(?P<ampm>[AaPp]\.?\s?[Mm]\.?|לפנה[\"״׳']?צ|אחה[\"״׳']?צ))?"
    r"\]?\s*(?:[-–]\s*)?(?P<rest>.*)$"
)
MAX_EXPORT_BYTES = 50 * 1024 * 1024


@dataclass
class ChatLink:
    url: str
    key: str
    when: datetime | None
    sender: str


@dataclass
class ParseResult:
    messages: int
    links_total: int
    video_links: list[ChatLink]   # deduped by key, earliest mention kept
    other_links: int


def read_export(path: Path) -> str:
    """Text of a .txt export, or of the chat .txt inside a .zip (media is never extracted)."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            txts = [i for i in zf.infolist() if i.filename.lower().endswith(".txt") and not i.is_dir()]
            if not txts:
                raise ValueError(f"{path.name}: no .txt chat file inside the zip")
            txts.sort(key=lambda i: (not (i.filename.endswith("_chat.txt") or "chat" in i.filename.lower()),
                                     -i.file_size))
            info = txts[0]
            if info.file_size > MAX_EXPORT_BYTES:
                raise ValueError(f"{info.filename} is larger than {MAX_EXPORT_BYTES // 2**20} MB")
            return zf.read(info).decode("utf-8-sig", "replace")
    if path.stat().st_size > MAX_EXPORT_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_EXPORT_BYTES // 2**20} MB")
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _date_order(dates: list[str]) -> str:
    """'ymd', 'dmy' or 'mdy' for the whole file."""
    firsts, seconds = [], []
    for d in dates:
        parts = re.split(r"[./-]", d)
        if len(parts[0]) == 4:
            return "ymd"
        firsts.append(int(parts[0]))
        seconds.append(int(parts[1]))
    if any(x > 12 for x in firsts):
        return "dmy"
    if any(x > 12 for x in seconds):
        return "mdy"
    return "dmy"


def _to_datetime(date: str, time: str, ampm: str | None, order: str) -> datetime | None:
    parts = [int(p) for p in re.split(r"[./-]", date)]
    if order == "ymd":
        y, m, d = parts
    elif order == "mdy":
        m, d, y = parts
    else:
        d, m, y = parts
    if y < 100:
        y += 2000
    tparts = [int(p) for p in re.split(r"[:.]", time)]
    hour, minute = tparts[0], tparts[1]
    second = tparts[2] if len(tparts) > 2 else 0
    if ampm:
        pm = ampm.lower().startswith("p") or ampm.startswith("אחה")
        if pm and hour < 12:
            hour += 12
        if not pm and hour == 12:
            hour = 0
    try:
        return datetime(y, m, d, hour, minute, second)
    except ValueError:
        return None


def parse_text(text: str) -> ParseResult:
    raw: list[tuple[str, str, str | None, str]] = []  # date, time, ampm, body
    for line in text.splitlines():
        m = _MSG.match(line)
        if m:
            raw.append((m["date"], m["time"], m["ampm"], m["rest"]))
        elif raw:
            d, t, ap, body = raw[-1]
            raw[-1] = (d, t, ap, body + "\n" + line)
    order = _date_order([r[0] for r in raw]) if raw else "dmy"

    found: dict[str, ChatLink] = {}
    total = other = 0
    for date, time, ampm, body in raw:
        sender, sep, msg = body.partition(": ")
        if not sep:
            sender, msg = "", body
        when = _to_datetime(date, time, ampm, order)
        for url in extract_urls(msg):
            total += 1
            try:
                n = normalize(url)
            except InvalidURL:
                other += 1
                continue
            if n.platform == "other":
                other += 1
                continue
            have = found.get(n.key)
            if have is None or (when and have.when and when < have.when):
                found[n.key] = ChatLink(url=url, key=n.key, when=when, sender=sender.strip("‎‏ "))
    links = sorted(found.values(), key=lambda link: link.when or datetime.min)
    return ParseResult(messages=len(raw), links_total=total, video_links=links, other_links=other)


def parse_export(path: Path) -> ParseResult:
    return parse_text(read_export(path))
