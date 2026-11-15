import zipfile
from datetime import datetime

from thejudge.ingest.whatsapp import parse_export, parse_text

ANDROID_24H = """\
14/11/2026, 09:05 - Messages and calls are end-to-end encrypted.
14/11/2026, 09:06 - Me: https://www.instagram.com/reel/AAA111/?igsh=abc
14/11/2026, 09:07 - Me: look at this one
it's great https://youtu.be/dQw4w9WgXcQ?si=zz
15/11/2026, 21:30 - Me: https://www.instagram.com/reel/AAA111/
15/11/2026, 21:31 - Me: https://github.com/anthropics/skills
"""

ANDROID_12H_US = """\
11/14/26, 9:06 AM - Me: https://www.instagram.com/reels/BBB222/
11/14/26, 1:45 PM - Me: https://www.tiktok.com/@x/video/7312345678901234567
"""

IPHONE = """\
‎[14/11/2026, 13:45:12] Me: ‎https://www.instagram.com/reel/CCC333/?utm_source=ig_web_copy_link
[14/11/2026, 13:46:00] Me: <attached: 00000012-PHOTO.jpg>
"""

HEBREW = """\
14.11.2026, 9:06 לפנה״צ - אני: https://www.instagram.com/reel/DDD444/
14.11.2026, 1:15 אחה״צ - אני: סרטון מעניין https://www.youtube.com/shorts/dQw4w9WgXcQ
"""


def test_android_24h_dedupes_and_keeps_earliest():
    r = parse_text(ANDROID_24H)
    assert r.messages == 5
    assert [link.key for link in r.video_links] == ["instagram:AAA111", "youtube:dQw4w9WgXcQ"]
    assert r.video_links[0].when == datetime(2026, 11, 14, 9, 6)
    assert r.video_links[1].when == datetime(2026, 11, 14, 9, 7)  # multi-line message
    assert r.links_total == 4 and r.other_links == 1


def test_android_12h_month_first():
    r = parse_text(ANDROID_12H_US)
    assert [link.when for link in r.video_links] == [datetime(2026, 11, 14, 9, 6), datetime(2026, 11, 14, 13, 45)]
    assert r.video_links[1].key == "tiktok:7312345678901234567"


def test_iphone_brackets_and_invisible_marks():
    r = parse_text(IPHONE)
    assert [link.key for link in r.video_links] == ["instagram:CCC333"]
    assert r.video_links[0].when == datetime(2026, 11, 14, 13, 45, 12)
    assert r.video_links[0].sender == "Me"


def test_hebrew_locale():
    r = parse_text(HEBREW)
    assert [(link.key, link.when.hour) for link in r.video_links] == [
        ("instagram:DDD444", 9), ("youtube:dQw4w9WgXcQ", 13)]
    assert r.video_links[0].sender == "אני"


def test_zip_export(tmp_path):
    z = tmp_path / "WhatsApp Chat with Me.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("WhatsApp Chat with Me.txt", ANDROID_24H)
        zf.writestr("IMG-20261114-WA0001.jpg", b"\xff\xd8")
    r = parse_export(z)
    assert len(r.video_links) == 2
    assert not (tmp_path / "IMG-20261114-WA0001.jpg").exists()  # media never extracted
