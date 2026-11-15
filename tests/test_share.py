"""Phase 5: PWA manifest, the Android share target and the cross-site guard."""
from __future__ import annotations

import json

from thejudge.db import DB
from test_web import AUTH, env  # noqa: F401  (pytest fixture)

IG_SHARE = "Check this out https://www.instagram.com/reel/NEWREEL123/?igsh=abc123 and more text"


def jobs(env):  # noqa: F811
    db = DB(env["run"].parents[1] / "thejudge.sqlite")
    try:
        return [dict(r) for r in db.conn.execute("SELECT id, url, source FROM jobs ORDER BY id")]
    finally:
        db.close()


def test_manifest_and_icons_are_public(env):  # noqa: F811
    c = env["client"]
    r = c.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = json.loads(r.text)
    assert m["share_target"]["action"] == "/share" and m["display"] == "standalone"
    for icon in m["icons"]:
        assert c.get(icon["src"]).status_code == 200
    assert c.get("/static/judge.png").status_code == 401        # only the icons folder is public
    assert '<link rel="manifest" href="/manifest.webmanifest">' in c.get("/", headers=AUTH).text


def test_share_queues_link_from_text(env):  # noqa: F811
    c = env["client"]
    assert c.get("/share", params={"text": IG_SHARE}).status_code == 401
    r = c.get("/share", params={"title": "Reel", "text": IG_SHARE}, headers={**AUTH, "Sec-Fetch-Site": "none"})
    assert r.status_code == 200 and "Queued <b>1</b> new reel" in r.text
    new = [j for j in jobs(env) if j["source"] == "share"]
    assert len(new) == 1 and "NEWREEL123" in new[0]["url"]
    r = c.get("/share", params={"url": "https://instagram.com/reel/NEWREEL123/"}, headers=AUTH)
    assert "That reel is already in the library" in r.text and len(jobs(env)) == 2   # the fixture job plus the shared one


def test_share_from_another_site_asks_first(env):  # noqa: F811
    c = env["client"]
    before = len(jobs(env))
    r = c.get("/share", params={"text": IG_SHARE}, headers={**AUTH, "Sec-Fetch-Site": "cross-site"})
    assert "Queue this reel?" in r.text and 'action="/share"' in r.text and len(jobs(env)) == before
    r = c.post("/share", data={"urls": "https://www.instagram.com/reel/NEWREEL123/"},
               headers={**AUTH, "Sec-Fetch-Site": "same-origin"})
    assert "Queued <b>1</b>" in r.text and len(jobs(env)) == before + 1


def test_share_without_video_link_and_hostile_text(env):  # noqa: F811
    c = env["client"]
    r = c.get("/share", params={"text": "<script>alert(1)</script> https://example.com/x"}, headers=AUTH)
    assert "found no Instagram" in r.text and "<script>alert(1)" not in r.text and "&lt;script&gt;" in r.text


def test_cross_site_posts_are_refused(env):  # noqa: F811
    c = env["client"]
    r = c.post("/add", data={"urls": IG_SHARE}, headers={**AUTH, "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert c.post("/add", data={"urls": IG_SHARE}, headers=AUTH).status_code == 200   # no header (curl): allowed
