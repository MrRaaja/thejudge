"""One URL -> one .md report. Steps: ingest, fetch, perceive, extract, verify, analyze, report.

Dependencies are injectable (``Deps``) so the whole flow runs in tests with fakes.
Phase 2 wraps this in a queue worker; until then the CLI calls ``run_url`` directly.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from thejudge import fetch as fetch_mod
from thejudge import perception as perception_mod
from thejudge.analyze import run_analysis
from thejudge.config import resolve_path
from thejudge.extract import extract_entities
from thejudge.ingest import normalize
from thejudge.joblog import JobLog
from thejudge.llm import backend_for_step
from thejudge.llm.base import LLMBackend, LLMRateLimited
from thejudge.report import past_reports_digest, render_report, slugify
from thejudge.verify import GitHubClient, verify_repos

# Job statuses (Phase 2 stores these in SQLite).
STATUSES = ("queued", "fetching", "transcribing", "analyzing", "done", "failed", "needs_cookies", "rate_limited")


@dataclass
class Deps:
    fetch: Callable[..., Any] = fetch_mod.fetch
    perceive: Callable[..., Any] = perception_mod.perceive
    llm_for_step: Callable[[str, dict], LLMBackend] = backend_for_step
    github: Callable[[dict], GitHubClient] = lambda cfg: GitHubClient(
        api_base=cfg.get("github", {}).get("api_base", "https://api.github.com"))


@dataclass
class JobResult:
    job_id: str
    status: str
    key: str
    job_dir: Path
    report_path: Path | None = None
    error: str | None = None
    timings: dict[str, float] = field(default_factory=dict)


def make_job_id(key: str, now: datetime) -> str:
    return f"{now:%Y%m%d-%H%M%S}-{hashlib.sha1(key.encode()).hexdigest()[:6]}"


def cleanup_old_videos(jobs_dir: Path, retention_days: float) -> int:
    """Delete downloaded videos older than the retention window. Keeps frames and text."""
    if not jobs_dir.exists():
        return 0
    cutoff = time.time() - retention_days * 86400
    removed = 0
    for video in jobs_dir.glob("*/fetch/video.*"):
        if video.suffix != ".json" and video.stat().st_mtime < cutoff:
            video.unlink(missing_ok=True)
            removed += 1
    return removed


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _set_status(job_dir: Path, status: str, **extra) -> None:
    path = job_dir / "job.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.update(status=status, updated=datetime.now(timezone.utc).isoformat(timespec="seconds"), **extra)
    _write_json(path, data)


def rerender(job_dir: Path, cfg: dict) -> Path:
    """Rebuild report.md from a finished job's saved artifacts. No fetch, no LLM calls."""
    from thejudge.analyze.schema import Analysis
    from thejudge.perception.base import Perception
    from thejudge.verify import Flag, RepoCheck

    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    fetched = json.loads((job_dir / "fetched.json").read_text(encoding="utf-8"))
    saved = json.loads((job_dir / "analysis.json").read_text(encoding="utf-8"))
    entities = json.loads((job_dir / "entities.json").read_text(encoding="utf-8"))
    checks = []
    for d in json.loads((job_dir / "verification.json").read_text(encoding="utf-8")):
        d["flags"] = [Flag(**f) for f in d.get("flags", [])]
        checks.append(RepoCheck(**d))
    norm = normalize(job["canonical"])
    processed = datetime.strptime(job["job_id"][:15], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    analysis = Analysis.model_validate(saved["analysis"])
    report = render_report(
        analysis=analysis, job_id=job["job_id"], source_url=norm.canonical, platform=norm.platform,
        fetched=fetched, perception=Perception.load(job_dir / "perception.json"), checks=checks,
        commands=entities.get("commands", []),
        prompt_versions=job.get("prompt_versions") or {"analyze": saved["prompt_version"]},
        models=job.get("models") or {"analyze": saved.get("model", "?")}, processed_at=processed)
    (job_dir / "report.md").write_text(report, encoding="utf-8")
    target = Path(job["report"]) if job.get("report") else (
        resolve_path(cfg["paths"]["data_dir"]) / "reports"
        / f"{processed:%Y-%m-%d}-{slugify(analysis.title)}-{job['job_id'][-6:]}.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(job_dir / "report.md", target)
    return target


def run_url(url: str, cfg: dict, deps: Deps | None = None, cookies: Path | None = None,
            job_id: str | None = None, on_status: Callable[[str], None] | None = None) -> JobResult:
    """Run every step for one URL. ``on_status`` hears fetching/transcribing/analyzing."""
    deps = deps or Deps()
    now = datetime.now(timezone.utc)
    norm = normalize(url)
    data_dir = resolve_path(cfg["paths"]["data_dir"])
    jobs_dir = resolve_path(cfg["paths"]["jobs_dir"])
    reports_dir = data_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    job_id = job_id or make_job_id(norm.key, now)
    job_dir = jobs_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    log = JobLog(job_dir / "job.log")
    result = JobResult(job_id=job_id, status="queued", key=norm.key, job_dir=job_dir)
    _set_status(job_dir, "queued", url=url, canonical=norm.canonical, key=norm.key, job_id=job_id)
    log.info("ingest", "normalized", canonical=norm.canonical, key=norm.key)

    fcfg = cfg.get("fetch", {})
    retention = float(fcfg.get("video_retention_days", 3))
    removed = cleanup_old_videos(jobs_dir, retention)
    if removed:
        log.info("retention", f"deleted {removed} old video(s)")
    if cookies is None and cfg["paths"].get("cookies_file"):
        cookies = resolve_path(cfg["paths"]["cookies_file"])

    def step(name: str, status: str | None = None):
        if status:
            result.status = status
            _set_status(job_dir, status)
            if on_status:
                on_status(status)
        return time.monotonic()

    try:
        t = step("fetch", "fetching")
        try:
            fetched = deps.fetch(norm.canonical, job_dir / "fetch", cookies=cookies,
                                 max_duration=int(fcfg.get("max_duration_seconds", 900)))
        except fetch_mod.FetchError as exc:
            result.status, result.error = exc.status, str(exc)
            _set_status(job_dir, exc.status, error=str(exc)[:500])
            log.error("fetch", "failed", status=exc.status, error=str(exc)[:300])
            return result
        fetched_d = {k: (str(v) if isinstance(v, Path) else v) for k, v in asdict(fetched).items()}
        _write_json(job_dir / "fetched.json", fetched_d)
        result.timings["fetch"] = time.monotonic() - t
        log.info("fetch", "downloaded", uploader=fetched.uploader, cookies=fetched.used_cookies,
                 seconds=round(result.timings["fetch"], 1))

        t = step("perceive", "transcribing")
        perception = deps.perceive(fetched.video, job_dir / "perception", cfg)
        perception.save(job_dir / "perception.json")
        result.timings["perceive"] = time.monotonic() - t
        log.info("perceive", "done", backend=perception.backend, source=perception.transcript_source,
                 language=perception.language, segments=len(perception.segments), frames=len(perception.frames),
                 seconds=round(result.timings["perceive"], 1))
        for note in perception.notes:
            log.warn("perceive", note)
        if retention == 0:
            fetched.video.unlink(missing_ok=True)

        transcript, ocr = perception.transcript_text(), perception.ocr_text()
        t = step("extract", "analyzing")
        extract_backend = deps.llm_for_step("extract", cfg)
        entities, extract_version = extract_entities(
            extract_backend, caption=fetched.description, transcript=transcript, ocr=ocr,
            workdir=job_dir / "llm_extract")
        _write_json(job_dir / "entities.json", entities.model_dump())
        result.timings["extract"] = time.monotonic() - t
        log.info("extract", "done", repos=[r.slug for r in entities.repos], skills=len(entities.skills),
                 commands=len(entities.commands))

        t = step("verify")
        checks = verify_repos(entities.repos, client=deps.github(cfg))
        _write_json(job_dir / "verification.json", [c.to_dict() for c in checks])
        result.timings["verify"] = time.monotonic() - t
        log.info("verify", "done", results={c.query: c.status for c in checks})

        t = step("analyze")
        analyze_backend = deps.llm_for_step("analyze", cfg)
        metadata = {
            "url": norm.canonical, "platform": norm.platform, "author": fetched.uploader,
            "posted": fetched.upload_date, "duration_seconds": perception.duration_seconds or fetched.duration,
            "hashtags": fetched.hashtags, "transcript_source": perception.transcript_source,
            "language": perception.language,
        }
        analysis, llm_result, analyze_version = run_analysis(
            analyze_backend, metadata=metadata, caption=fetched.description, transcript=transcript, ocr=ocr,
            entities=entities, checks=checks,
            past_reports=past_reports_digest(reports_dir, exclude_job=job_id, exclude_url=norm.canonical),
            notes=perception.notes, workdir=job_dir / "llm_analyze")
        _write_json(job_dir / "analysis.json", {
            "analysis": analysis.model_dump(), "prompt_version": analyze_version,
            "backend": llm_result.backend, "model": llm_result.model,
            "duration_seconds": llm_result.duration_seconds, "envelope": llm_result.raw})
        result.timings["analyze"] = time.monotonic() - t
        log.info("analyze", "done", verdict=analysis.verdict, reliability=analysis.reliability_score,
                 relevance=analysis.relevance_score, usefulness=analysis.usefulness_score,
                 seconds=round(result.timings["analyze"], 1))

        prompt_versions = {"extract": extract_version, "analyze": analyze_version}
        models = {"extract": getattr(extract_backend, "model", "?"), "analyze": llm_result.model}
        _set_status(job_dir, "analyzing", prompt_versions=prompt_versions, models=models)
        report = render_report(
            analysis=analysis, job_id=job_id, source_url=norm.canonical, platform=norm.platform,
            fetched=fetched_d, perception=perception, checks=checks, commands=entities.commands,
            prompt_versions=prompt_versions, models=models, processed_at=now)
        (job_dir / "report.md").write_text(report, encoding="utf-8")
        report_path = reports_dir / f"{now:%Y-%m-%d}-{slugify(analysis.title)}-{job_id[-6:]}.md"
        shutil.copyfile(job_dir / "report.md", report_path)
        result.report_path = report_path
        result.status = "done"
        _set_status(job_dir, "done", report=str(report_path), timings=result.timings)
        log.info("report", "written", path=str(report_path))
        return result

    except LLMRateLimited as exc:
        result.status, result.error = "rate_limited", str(exc)
        _set_status(job_dir, "rate_limited", error=str(exc)[:500])
        log.error("llm", "rate limited", error=str(exc)[:300])
        return result
    except Exception as exc:  # noqa: BLE001 - every failure must land in the job log
        result.status, result.error = "failed", f"{type(exc).__name__}: {exc}"
        _set_status(job_dir, "failed", error=result.error[:500])
        log.error(result.status, "failed", error=result.error[:500])
        return result
