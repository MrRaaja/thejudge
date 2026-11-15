import pytest

from thejudge.ingest import InvalidURL, extract_urls, is_video_url, normalize

SAME_REEL = [
    "https://www.instagram.com/reel/DfmYSWGidmz/?mdxt=MW9zeHh6Ym5jYnpsMA==",
    "https://instagram.com/reel/DfmYSWGidmz",
    "https://www.instagram.com/reels/DfmYSWGidmz/?igsh=abc123",
    "https://www.instagram.com/p/DfmYSWGidmz/",
    "instagram.com/msbintel/reel/DfmYSWGidmz/?utm_source=ig_web_copy_link",
    "https://m.instagram.com/reel/DfmYSWGidmz/#comments",
]


@pytest.mark.parametrize("url", SAME_REEL)
def test_instagram_variants_share_a_key(url):
    n = normalize(url)
    assert n.key == "instagram:DfmYSWGidmz"
    assert n.canonical == "https://www.instagram.com/reel/DfmYSWGidmz/"
    assert n.platform == "instagram"


@pytest.mark.parametrize("url", [
    "https://youtu.be/dQw4w9WgXcQ?si=xyz",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&feature=share",
    "https://youtube.com/shorts/dQw4w9WgXcQ?feature=share",
    "https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=30s",
    "https://www.youtube.com/embed/dQw4w9WgXcQ",
])
def test_youtube_variants(url):
    assert normalize(url).key == "youtube:dQw4w9WgXcQ"


def test_tiktok():
    a = normalize("https://www.tiktok.com/@someone/video/7312345678901234567?is_from_webapp=1&sender_device=pc")
    assert a.key == "tiktok:7312345678901234567"
    assert a.canonical == "https://www.tiktok.com/@someone/video/7312345678901234567"
    assert normalize("https://vm.tiktok.com/ZMabc123/").key == "tiktok-short:ZMabc123"


def test_other_urls_drop_tracking_only():
    n = normalize("https://example.com/post/1/?utm_source=x&id=5&fbclid=zz#top")
    assert n.canonical == "https://example.com/post/1?id=5"
    assert n.platform == "other"


def test_invalid():
    with pytest.raises(InvalidURL):
        normalize("https://www.instagram.com/msbintel/")
    with pytest.raises(InvalidURL):
        normalize("not a url")


def test_extract_urls_from_chat_text():
    text = ("check this https://www.instagram.com/reel/AAA111/?igsh=x, and also "
            "(https://youtu.be/dQw4w9WgXcQ). ‏https://example.com/a…")
    assert extract_urls(text) == [
        "https://www.instagram.com/reel/AAA111/?igsh=x",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://example.com/a",
    ]
    assert is_video_url("https://youtu.be/dQw4w9WgXcQ")
    assert not is_video_url("https://example.com/a")
