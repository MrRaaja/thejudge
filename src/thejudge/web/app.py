"""The Judge dashboard: FastAPI + Jinja2 + htmx (vendored, no CDN, no JS build).

Security:
- HTTP basic auth on every route except /healthz, the PWA manifest and its icons (browsers fetch
  those without credentials; they hold nothing private). Credentials come from JUDGE_USER and
  JUDGE_PASSWORD in .env. Without them the app refuses to serve (503).
- Everything shown came from untrusted videos (via the LLM), so Jinja autoescaping stays on,
  report markdown is rendered with raw HTML disabled, and a strict CSP allows only same-origin
  scripts.
- Requests that change something are refused when the browser marks them cross-site
  (Sec-Fetch-Site), since basic auth credentials ride along on cross-site forms. The share target
  (GET /share) queues directly only when the browser says the user started it (Sec-Fetch-Site
  none or same-origin); otherwise it asks for a tap first.
- Frame and log files are served only from inside data/jobs/<run_id>/ (no path traversal).
- JUDGE_DEV_NOAUTH=1 disables auth for requests from 127.0.0.1, for local preview of a copied
  data folder on the PC only. Never set it on the server: tailscale serve also connects
  from 127.0.0.1.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt

from thejudge.config import load_config, resolve_path, secret
from thejudge.db import DB
from thejudge.ingest import InvalidURL, extract_urls, is_video_url
from thejudge.recommend import last_run, options as recommend_options
from thejudge.recommend.clusters import cluster_of, find_clusters

HERE = Path(__file__).parent
FEEDBACK_KINDS = {"up": "👍 Useful", "down": "👎 Not useful", "applied": "✅ Applied it",
                  "didnt_work": "⚠️ Didn't work"}
VERDICTS = {"apply_now": "Apply now", "try_later": "Try later", "reference_only": "Reference", "skip": "Skip"}
STATUS_LABEL = {"queued": "Queued", "fetching": "Fetching", "transcribing": "Transcribing",
                "analyzing": "Analyzing", "done": "Done", "failed": "Failed",
                "needs_cookies": "Needs cookies", "rate_limited": "Rate limited"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
PUBLIC_PATHS = ("/healthz", "/manifest.webmanifest", "/static/icons/")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MANIFEST = {
    "name": "The Judge",
    "short_name": "The Judge",
    "description": "Sift video links into reliability and relevance reports.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#0b0e26",
    "theme_color": "#0b1030",
    "icons": [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
    # Android share sheet -> The Judge. Apps put the link in `text` (Instagram) or `url`.
    "share_target": {"action": "/share", "method": "GET",
                     "params": {"title": "title", "text": "text", "url": "url"}},
}

_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")


def render_markdown(text: str) -> str:
    # markdown-it writes table alignment as style="text-align:x", which the CSP blocks;
    # turn it into a class so the CSP can stay at style-src 'self'.
    return re.sub(r' style="text-align:(left|center|right)"', r' class="al-\1"', _md.render(text))


def report_body(markdown_text: str) -> str:
    """The report from its first section up to the source-material appendix.

    The page header already shows the title, summary line, scores and source, so the report's
    own preamble (everything before the first `## ` heading) is dropped too.
    """
    body = re.sub(r"^---\n.*?\n---\n", "", markdown_text, count=1, flags=re.DOTALL)
    body = body.split("\n## Source material", 1)[0]
    first = re.search(r"^## ", body, flags=re.MULTILINE)
    return body[first.start():] if first else re.sub(r"^# .*\n", "", body.lstrip(), count=1)


def create_app(cfg: dict | None = None) -> FastAPI:
    cfg = cfg or load_config()
    data_dir = resolve_path(cfg["paths"]["data_dir"])
    jobs_dir = resolve_path(cfg["paths"]["jobs_dir"])
    db_path = data_dir / "thejudge.sqlite"
    user, password = secret("JUDGE_USER"), secret("JUDGE_PASSWORD")
    dev_noauth = os.environ.get("JUDGE_DEV_NOAUTH") == "1"

    app = FastAPI(title="The Judge", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(VERDICTS=VERDICTS, STATUS_LABEL=STATUS_LABEL, FEEDBACK_KINDS=FEEDBACK_KINDS,
                                 dev_noauth=dev_noauth)
    templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else []
    rec_opts = recommend_options(cfg)

    def db() -> DB:
        return DB(db_path)

    @app.middleware("http")
    async def auth_and_headers(request: Request, call_next):
        if request.method in UNSAFE_METHODS and request.headers.get("sec-fetch-site") == "cross-site":
            return PlainTextResponse("Cross-site request refused", status_code=403)
        if not request.url.path.startswith(PUBLIC_PATHS):
            local = request.client is not None and request.client.host in ("127.0.0.1", "::1")
            if not (dev_noauth and local):
                if not (user and password):
                    return PlainTextResponse("Set JUDGE_USER and JUDGE_PASSWORD in .env", status_code=503)
                if not _check_basic(request.headers.get("authorization", ""), user, password):
                    return Response("Authentication required", status_code=401,
                                    headers={"WWW-Authenticate": 'Basic realm="The Judge", charset="UTF-8"'})
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    # ---- dashboard ---------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, q: str = "", verdict: str = "", tag: str = "", sort: str = "processed",
              dir: str = "desc"):
        d = db()
        try:
            rows = d.search_reports(q=q, verdict=verdict, tag=tag, sort=sort, desc=dir != "asc")
            return templates.TemplateResponse(request, "index.html", {
                "rows": rows, "tags": d.all_tags(), "q": q, "verdict": verdict, "tag": tag, "sort": sort,
                "dir": dir, "jobs": d.active_jobs(), "counts": d.counts(), "paused": d.get_meta("paused_until"),
                "recs": d.recommendations(status="new", min_score=rec_opts["min_score_shown"], limit=4),
                "rec_compact": True,
                "top_rec": next(iter(d.recommendations(status="new", min_score=1, limit=1)), None),
            })
        finally:
            d.close()

    @app.get("/partials/queue", response_class=HTMLResponse)
    def queue_partial(request: Request):
        d = db()
        try:
            return templates.TemplateResponse(request, "_queue.html", {
                "jobs": d.active_jobs(), "counts": d.counts(), "paused": d.get_meta("paused_until")})
        finally:
            d.close()

    @app.post("/add", response_class=HTMLResponse)
    def add(request: Request, urls: str = Form("")):
        d = db()
        try:
            added, known, invalid, _ = _enqueue_text(d, urls, source="web")
            message = f"Queued {added}" + (f", {known} already known" if known else "") + \
                      (f", {invalid} not video URLs" if invalid else "")
            return templates.TemplateResponse(request, "_queue.html", {
                "jobs": d.active_jobs(), "counts": d.counts(), "paused": d.get_meta("paused_until"),
                "message": message})
        finally:
            d.close()

    # ---- phone: PWA manifest and the Android share target -----------------------------------

    @app.get("/manifest.webmanifest")
    def manifest():
        return Response(json.dumps(MANIFEST), media_type="application/manifest+json")

    def share_page(request: Request, shared: str, queue_now: bool):
        found = [u for u in dict.fromkeys(extract_urls(shared)) if is_video_url(u)]
        ctx = {"shared": shared, "found": found, "done": False, "jobs": []}
        if found and queue_now:
            d = db()
            try:
                ctx.update(_share_result(d, found))
            finally:
                d.close()
        return templates.TemplateResponse(request, "share.html", ctx)

    @app.get("/share", response_class=HTMLResponse)
    def share(request: Request, title: str = "", text: str = "", url: str = ""):
        shared = "\n".join(s for s in (url, text, title) if s)[:4000]
        started_by_user = request.headers.get("sec-fetch-site", "none") in ("none", "same-origin")
        return share_page(request, shared, started_by_user)

    @app.post("/share", response_class=HTMLResponse)
    def share_confirm(request: Request, urls: str = Form("")):
        return share_page(request, urls[:4000], True)

    @app.post("/requeue/{job_id}", response_class=HTMLResponse)
    def requeue(request: Request, job_id: int):
        d = db()
        try:
            job = d.job(job_id)
            if job is None:
                raise HTTPException(404)
            d.enqueue(job["canonical"], force=True)
            if request.headers.get("hx-target") == "queue":
                return templates.TemplateResponse(request, "_queue.html", {
                    "jobs": d.active_jobs(), "counts": d.counts(), "paused": d.get_meta("paused_until")})
            return HTMLResponse('<span class="note">Queued for re-analysis. Watch the queue on the dashboard.</span>')
        finally:
            d.close()

    # ---- recommendations and clusters (Phase 4) -----------------------------------------------

    @app.get("/for-you", response_class=HTMLResponse)
    def for_you(request: Request):
        d = db()
        try:
            when, status = last_run(d)
            return templates.TemplateResponse(request, "for_you.html", {
                "new": d.recommendations(status="new"), "saved": d.recommendations(status="saved"),
                "dismissed": d.recommendations(status="dismissed"), "min_shown": rec_opts["min_score_shown"],
                "last_when": when, "last_status": status})
        finally:
            d.close()

    @app.post("/rec/{rec_id}/{action}", response_class=HTMLResponse)
    def rec_action(request: Request, rec_id: int, action: str):
        status = {"save": "saved", "dismiss": "dismissed", "restore": "new"}.get(action)
        if status is None:
            raise HTTPException(400, "unknown action")
        d = db()
        try:
            if d.recommendation(rec_id) is None:
                raise HTTPException(404)
            d.set_recommendation_status(rec_id, status)
            if status == "dismissed":
                return HTMLResponse("")  # htmx removes the card
            return templates.TemplateResponse(request, "_rec.html", {
                "r": d.recommendation(rec_id), "rec_compact": request.headers.get("hx-target", "").startswith("rec-c")})
        finally:
            d.close()

    @app.get("/clusters", response_class=HTMLResponse)
    def clusters_page(request: Request):
        d = db()
        try:
            rows = d.interest_rows()
            return templates.TemplateResponse(request, "clusters.html", {
                "clusters": find_clusters(rows), "total": len(rows)})
        finally:
            d.close()

    # ---- report ------------------------------------------------------------------------------

    @app.get("/job/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: int, run: str | None = None):
        d = db()
        try:
            job = d.job(job_id)
            if job is None:
                raise HTTPException(404)
            reports = d.reports_for_job(job_id)
            report = next((r for r in reports if r["run_id"] == run), reports[0] if reports else None)
            ctx = {"job": job, "reports": reports, "report": report, "feedback": d.feedback_for_job(job_id),
                   "cluster": cluster_of(find_clusters(d.interest_rows()), job_id)}
            if report:
                run_dir = _run_dir(jobs_dir, report["run_id"])
                path = Path(report["path"])
                md_text = path.read_text(encoding="utf-8") if path.exists() else \
                    (run_dir / "report.md").read_text(encoding="utf-8")
                perception = _read_json(run_dir / "perception.json")
                fetched = _read_json(run_dir / "fetched.json")
                ctx.update(
                    analysis=json.loads(report["analysis_json"]),
                    body_html=render_markdown(report_body(md_text)),
                    frames=[{"url": f"/frames/{report['run_id']}/{rel}", "t": f.get("timestamp", 0)}
                            for f in perception.get("frames", []) if (rel := _rel_frame(f.get("path", ""), report["run_id"]))],
                    segments=perception.get("segments", []),
                    ocr_frames=[f for f in perception.get("frames", []) if (f.get("ocr") or f.get("ocr_extra"))],
                    caption=fetched.get("description", ""),
                )
            return templates.TemplateResponse(request, "job.html", ctx)
        finally:
            d.close()

    @app.get("/report/{report_id}.md")
    def download(report_id: int):
        d = db()
        try:
            r = d.report(report_id)
        finally:
            d.close()
        if r is None:
            raise HTTPException(404)
        path = Path(r["path"])
        if not path.exists():
            path = _run_dir(jobs_dir, r["run_id"]) / "report.md"
        return FileResponse(path, media_type="text/markdown; charset=utf-8", filename=path.name)

    @app.post("/feedback/{job_id}/{kind}", response_class=HTMLResponse)
    def feedback(request: Request, job_id: int, kind: str, note: str = Form("")):
        if kind not in FEEDBACK_KINDS:
            raise HTTPException(400)
        d = db()
        try:
            if d.job(job_id) is None:
                raise HTTPException(404)
            d.add_feedback(job_id, kind, note.strip() or None)
            return templates.TemplateResponse(request, "_feedback.html",
                                              {"job_id": job_id, "feedback": d.feedback_for_job(job_id)})
        finally:
            d.close()

    @app.get("/frames/{run_id}/{rel:path}")
    def frame(run_id: str, rel: str):
        run_dir = _run_dir(jobs_dir, run_id)
        target = (run_dir / rel).resolve()
        if run_dir.resolve() not in target.parents or target.suffix.lower() not in IMAGE_SUFFIXES \
                or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/log/{run_id}", response_class=HTMLResponse)
    def log(request: Request, run_id: str):
        path = _run_dir(jobs_dir, run_id) / "job.log"
        if not path.is_file():
            raise HTTPException(404)
        lines = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                lines.append(json.loads(raw))
            except json.JSONDecodeError:
                lines.append({"msg": raw})
        return templates.TemplateResponse(request, "log.html", {"run_id": run_id, "lines": lines})

    # ---- export bundle -----------------------------------------------------------------------

    @app.post("/export")
    def export(ids: list[int] = Form(default=[]), fmt: str = Form("md")):
        if not ids:
            raise HTTPException(400, "Select at least one report")
        d = db()
        try:
            reports = [r for r in (d.report(i) for i in ids) if r is not None]
        finally:
            d.close()
        files = []
        for r in reports:
            path = Path(r["path"])
            if not path.exists():
                path = _run_dir(jobs_dir, r["run_id"]) / "report.md"
            files.append((path.name, path.read_text(encoding="utf-8")))
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if fmt == "zip":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for name, text in files:
                    zf.writestr(name, text)
            return Response(buf.getvalue(), media_type="application/zip",
                            headers={"Content-Disposition": f'attachment; filename="thejudge-{stamp}.zip"'})
        return Response(bundle_markdown(files, stamp), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="thejudge-bundle-{stamp}.md"'})

    # ---- WhatsApp import ---------------------------------------------------------------------

    @app.get("/import", response_class=HTMLResponse)
    def import_form(request: Request):
        return templates.TemplateResponse(request, "import.html", {})

    @app.post("/import", response_class=HTMLResponse)
    async def import_upload(request: Request, file: UploadFile = File(...), since: str = Form(""),
                            confirm: str = Form("")):
        from thejudge.ingest.whatsapp import MAX_EXPORT_BYTES, parse_export

        data = await file.read(MAX_EXPORT_BYTES + 1)
        if len(data) > MAX_EXPORT_BYTES:
            raise HTTPException(413, "Export is too large")
        suffix = ".zip" if (file.filename or "").lower().endswith(".zip") else ".txt"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"export{suffix}"
            path.write_bytes(data)
            try:
                result = parse_export(path)
            except (ValueError, zipfile.BadZipFile) as exc:
                return templates.TemplateResponse(request, "import.html", {"error": str(exc)})
        links = result.video_links
        if since:
            cutoff = datetime.fromisoformat(since)
            links = [link for link in links if link.when is None or link.when >= cutoff]
        d = db()
        try:
            known = {r["key"] for r in d.conn.execute("SELECT key FROM jobs")}
            queued = 0
            if confirm:
                for link in links:
                    _, created = d.enqueue(link.url, source="whatsapp",
                                           source_date=link.when.isoformat(timespec="minutes") if link.when else None)
                    queued += created
            return templates.TemplateResponse(request, "import.html", {
                "result": result, "links": links, "known": known, "since": since, "confirmed": bool(confirm),
                "queued": queued, "filename": file.filename})
        finally:
            d.close()

    return app


def bundle_markdown(files: list[tuple[str, str]], stamp: str) -> str:
    """One .md to upload to Claude: an index, then each report with its frontmatter kept as YAML."""
    titles = []
    for name, text in files:
        m = re.search(r"^title: (.*)$", text, re.MULTILINE)
        titles.append(m.group(1).strip().strip("'\"") if m else name)
    out = [f"# The Judge bundle ({stamp})", "", f"{len(files)} reports. Each section begins with that report's "
           "metadata (scores, verdict, tags) as YAML.", ""]
    out += [f"{i}. {t}" for i, t in enumerate(titles, 1)]
    for (name, text), title in zip(files, titles):
        front, body = "", text
        m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
        if m:
            front, body = m.group(1), m.group(2)
        # Demote every heading one level so each report nests under the bundle title.
        body = re.sub(r"^(#{1,5}) ", r"#\1 ", body.lstrip(), flags=re.MULTILINE)
        out += ["", "---", "", f"<!-- {name} -->"]
        if front:
            out += ["```yaml", front, "```", ""]
        out.append(body)
    return "\n".join(out) + "\n"


def _enqueue_text(d: DB, text: str, source: str) -> tuple[int, int, int, list[int]]:
    """Queue every video URL in free text. Returns (added, already known, invalid, job ids)."""
    added, known, invalid, ids = 0, 0, 0, []
    for url in extract_urls(text) or text.split():
        if not is_video_url(url):
            invalid += 1
            continue
        try:
            job_id, created = d.enqueue(url, source=source)
        except InvalidURL:
            invalid += 1
            continue
        added += created
        known += not created
        ids.append(job_id)
    return added, known, invalid, ids


def _share_result(d: DB, urls: list[str]) -> dict:
    added, known, _, ids = _enqueue_text(d, "\n".join(urls), source="share")
    jobs = [d.conn.execute("SELECT id, url, status FROM jobs WHERE id=?", (i,)).fetchone() for i in ids]
    return {"done": True, "added": added, "known": known, "jobs": [dict(j) for j in jobs if j]}


def _check_basic(header: str, user: str, password: str) -> bool:
    if not header.lower().startswith("basic "):
        return False
    try:
        got_user, _, got_pass = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return secrets.compare_digest(got_user.encode(), user.encode()) & \
        secrets.compare_digest(got_pass.encode(), password.encode())


def _run_dir(jobs_dir: Path, run_id: str) -> Path:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-z]{6}", run_id):
        raise HTTPException(404)
    return jobs_dir / run_id


def _rel_frame(path: str, run_id: str) -> str | None:
    """Frame path relative to its run dir (perception.json stores absolute server paths)."""
    norm = path.replace("\\", "/")
    marker = f"/{run_id}/"
    if marker not in norm:
        return None
    return norm.split(marker, 1)[1]


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


app = None  # created by `thejudge web`; tests call create_app(cfg)
