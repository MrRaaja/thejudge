"""Dashboard tests: auth, escaping of hostile content, file serving, feedback, export, import."""
from __future__ import annotations

import base64
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

import test_pipeline as tp
from thejudge.db import DB
from thejudge.llm.fake import FakeBackend
from thejudge.pipeline import run_url
from thejudge.web.app import bundle_markdown, create_app

AUTH = {"Authorization": "Basic " + base64.b64encode(b"me:s3cret").decode()}
HOSTILE = {**tp.ANALYSIS,
           "title": "Skill <script>alert(1)</script> pack",
           "summary": ["<img src=x onerror=alert(2)> injected", "normal bullet"]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_USER", "me")
    monkeypatch.setenv("JUDGE_PASSWORD", "s3cret")
    monkeypatch.delenv("JUDGE_DEV_NOAUTH", raising=False)
    cfg = {"paths": {"data_dir": str(tmp_path / "data"), "jobs_dir": str(tmp_path / "data" / "jobs"),
                     "cookies_file": ""}, "fetch": {"video_retention_days": 0}, "perception": {}}
    result = run_url(tp.URL, cfg, deps=tp.deps_with(FakeBackend([tp.EXTRACT, HOSTILE])))
    db = DB(tmp_path / "data" / "thejudge.sqlite")
    job_id, _ = db.enqueue(tp.URL)
    db.set_status(job_id, "done", run_id=result.job_dir.name)
    report_id = db.index_run(job_id, result.job_dir, result.report_path)
    db.close()
    client = TestClient(create_app(cfg))
    return {"client": client, "cfg": cfg, "job_id": job_id, "report_id": report_id, "run": result.job_dir}


def test_auth_required(env):
    c = env["client"]
    assert c.get("/").status_code == 401
    assert c.get("/", headers={"Authorization": "Basic " + base64.b64encode(b"me:wrong").decode()}).status_code == 401
    assert c.get("/healthz").status_code == 200
    r = c.get("/", headers=AUTH)
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["content-security-policy"]


def test_refuses_without_configured_credentials(env, monkeypatch):
    monkeypatch.delenv("JUDGE_USER")
    monkeypatch.delenv("JUDGE_PASSWORD")
    monkeypatch.setattr("thejudge.config.load_dotenv", lambda path=None: {})
    c = TestClient(create_app(env["cfg"]))
    assert c.get("/", headers=AUTH).status_code == 503


def test_dashboard_lists_and_filters(env):
    c = env["client"]
    page = c.get("/", headers=AUTH).text
    assert "Skill &lt;script&gt;alert(1)&lt;/script&gt; pack" in page
    assert "<script>alert(1)" not in page
    assert "trading" in page
    assert "Skill &lt;script" in c.get("/?q=stock+market", headers=AUTH).text      # transcript search
    assert "No reports match" in c.get("/?verdict=apply_now", headers=AUTH).text
    assert "Skill &lt;script" in c.get("/?tag=hype&sort=relevance&dir=asc", headers=AUTH).text


def test_report_page_escapes_hostile_content(env):
    c = env["client"]
    page = c.get(f"/job/{env['job_id']}", headers=AUTH).text
    assert "<script>alert(1)" not in page
    assert "<img src=x onerror" not in page
    assert "&lt;img src=x onerror=alert(2)&gt; injected" in page
    assert "keschincariol/day-trader-skill" in page
    assert "Claude just might have hacked the stock market" in page   # transcript section
    assert " style=" not in page                                       # CSP: style-src 'self'
    assert "<strong>Verdict:" not in page                              # report preamble not repeated


def test_frames_are_confined_to_the_run_dir(env):
    c, run = env["client"], env["run"]
    (run / "perception").mkdir(exist_ok=True)
    (run / "perception" / "f_001.jpg").write_bytes(b"\xff\xd8jpeg")
    (run / "secret.txt").write_text("nope")
    ok = c.get(f"/frames/{run.name}/perception/f_001.jpg", headers=AUTH)
    assert ok.status_code == 200 and ok.content.startswith(b"\xff\xd8")
    assert c.get(f"/frames/{run.name}/secret.txt", headers=AUTH).status_code == 404
    assert c.get(f"/frames/{run.name}/../../thejudge.sqlite", headers=AUTH).status_code == 404
    assert c.get("/frames/..%2F..%2Fetc/passwd", headers=AUTH).status_code == 404
    assert c.get(f"/log/{run.name}", headers=AUTH).status_code == 200
    assert c.get("/log/not-a-run-id", headers=AUTH).status_code == 404


def test_feedback_and_requeue(env):
    c, job_id = env["client"], env["job_id"]
    r = c.post(f"/feedback/{job_id}/applied", data={"note": "works <b>great</b>"}, headers=AUTH)
    assert r.status_code == 200 and "Applied it" in r.text and "&lt;b&gt;great" in r.text
    assert c.post(f"/feedback/{job_id}/bogus", headers=AUTH).status_code == 400
    assert "Queued for re-analysis" in c.post(f"/requeue/{job_id}", headers=AUTH).text
    db = DB(env["run"].parents[1] / "thejudge.sqlite")
    assert db.job(job_id)["status"] == "queued"
    assert [f["kind"] for f in db.feedback_for_job(job_id)] == ["applied"]
    db.close()


def test_add_urls(env):
    c = env["client"]
    text = ("look https://youtu.be/dQw4w9WgXcQ?si=1 and https://www.instagram.com/reel/DfmYSWGidmz/?igsh=x "
            "and https://example.com/blog")
    r = c.post("/add", data={"urls": text}, headers=AUTH)
    assert "Queued 1, 1 already known, 1 not video URLs" in r.text
    assert "youtube.com/watch?v=dQw4w9WgXcQ" in r.text


def test_export_bundle_md_and_zip(env):
    c, rid = env["client"], env["report_id"]
    md = c.post("/export", data={"ids": [rid], "fmt": "md"}, headers=AUTH)
    assert md.status_code == 200 and "attachment" in md.headers["content-disposition"]
    assert md.text.startswith("# The Judge bundle") and "```yaml" in md.text and "## Skill <script>" in md.text
    z = c.post("/export", data={"ids": [rid], "fmt": "zip"}, headers=AUTH)
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert len(names) == 1 and names[0].endswith(".md")
    assert c.post("/export", data={"fmt": "md"}, headers=AUTH).status_code in (400, 422)


def test_bundle_demotes_headings():
    out = bundle_markdown([("a.md", "---\ntitle: A\n---\n# A\n\n## Summary\n- x\n")], "2026-11-14")
    assert "\n## A\n" in out and "\n### Summary\n" in out and "1. A" in out


def test_whatsapp_import_preview_then_confirm(env):
    c = env["client"]
    export = ("14/11/2026, 09:06 - Me: https://www.instagram.com/reel/DfmYSWGidmz/?igsh=x\n"
              "14/11/2026, 09:07 - Me: https://youtu.be/dQw4w9WgXcQ\n").encode()
    preview = c.post("/import", files={"file": ("chat.txt", export, "text/plain")}, headers=AUTH)
    assert preview.status_code == 200
    assert "<b>1</b> new, 1 already known" in preview.text
    db = DB(env["run"].parents[1] / "thejudge.sqlite")
    assert len(db.jobs()) == 1  # preview queued nothing
    done = c.post("/import", files={"file": ("chat.txt", export, "text/plain")}, data={"confirm": "1"},
                  headers=AUTH)
    assert "Queued 1 new videos" in done.text
    assert db.job(2)["source"] == "whatsapp" and db.job(2)["source_date"] == "2026-11-14T09:07"
    db.close()
    bad = c.post("/import", files={"file": ("chat.zip", b"not a zip", "application/zip")}, headers=AUTH)
    assert bad.status_code == 200 and 'class="err"' in bad.text
