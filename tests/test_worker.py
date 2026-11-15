"""Queue + worker behaviour with a fake run function and a controllable clock."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from thejudge.db import DB
from thejudge.pipeline import JobResult
from thejudge.worker import PAUSE_KEY, Worker

T0 = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
CFG = {"limits": {"max_analyses_per_hour": 2, "max_analyses_per_day": 40, "max_attempts": 3,
                  "backoff_base_seconds": 60}}


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "t.sqlite")
    yield d
    d.close()


def fake_run(outcomes: list[str], statuses_seen: list | None = None):
    def run(url, cfg, job_id=None, on_status=None):
        if on_status:
            for s in ("transcribing", "analyzing"):
                on_status(s)
                if statuses_seen is not None:
                    statuses_seen.append(s)
        status = outcomes.pop(0)
        return JobResult(job_id=job_id, status=status, key="k", job_dir=Path("."), error=f"{status}!")
    return run


def test_enqueue_dedupes_and_keeps_earliest_date(db):
    a, created = db.enqueue("https://www.instagram.com/reel/AAA/?igsh=x", source="whatsapp",
                            source_date="2026-05-02T10:00")
    b, again = db.enqueue("https://instagram.com/p/AAA", source="whatsapp", source_date="2026-03-01T09:00")
    assert created and not again and a == b
    assert db.job(a)["source_date"] == "2026-03-01T09:00"


def test_failure_retries_with_backoff_then_gives_up(db):
    clock = Clock()
    db.enqueue("https://youtu.be/dQw4w9WgXcQ")
    w = Worker(db, CFG, run=fake_run(["failed", "failed", "failed"]), now=clock, echo=lambda m: None)
    assert w.run_once() == "retry"
    job = db.job(1)
    assert job["status"] == "queued" and job["attempts"] == 1
    assert w.run_once() is None            # not due yet (60 s backoff)
    clock.advance(61)
    assert w.run_once() == "retry"          # attempt 2, next backoff 120 s
    clock.advance(121)
    assert w.run_once() == "failed"         # attempt 3 = max: stops for good
    assert db.job(1)["status"] == "failed"
    clock.advance(10_000)
    assert w.run_once() is None             # never loops on a failed job


def test_rate_limit_pauses_whole_queue_without_counting_attempt(db):
    clock = Clock()
    db.enqueue("https://youtu.be/dQw4w9WgXcQ")
    db.enqueue("https://www.instagram.com/reel/BBB/")
    w = Worker(db, CFG, run=fake_run(["rate_limited", "rate_limited"]), now=clock, echo=lambda m: None)
    assert w.run_once() == "rate_limited"
    assert db.job(1)["attempts"] == 0 and db.get_meta(PAUSE_KEY)
    assert w.seconds_until_allowed() == pytest.approx(60)
    assert w.run_once() is None             # job 2 waits too
    clock.advance(61)
    assert w.run_once() == "rate_limited"   # same job retried first, pause doubles
    assert w.seconds_until_allowed() == pytest.approx(120)


def test_hourly_cap(db, monkeypatch):
    clock = Clock()
    for i in range(3):
        db.enqueue(f"https://www.instagram.com/reel/C{i}/")
    w = Worker(db, CFG, run=fake_run(["done"] * 3), now=clock, echo=lambda m: None)
    monkeypatch.setattr(db, "index_run", lambda *a: None)
    counts = iter([0, 0, 2])  # analyses in the last hour, as the worker asks before each job
    monkeypatch.setattr(db, "analyses_since", lambda since: next(counts) if since > T0 - timedelta(hours=2) else 0)
    assert w.run_once() == "done"
    assert w.run_once() == "done"
    assert w.run_once() is None             # cap of 2 per hour reached


def test_live_status_and_needs_cookies(db):
    seen = []
    db.enqueue("https://www.instagram.com/reel/DDD/")
    w = Worker(db, CFG, run=fake_run(["needs_cookies"], seen), now=Clock(), echo=lambda m: None)
    assert w.run_once() == "needs_cookies"
    assert seen == ["transcribing", "analyzing"]
    assert db.job(1)["status"] == "needs_cookies"
    assert w.run_once() is None             # parked until requeued
    db.enqueue("https://www.instagram.com/reel/DDD/", force=True)
    assert db.job(1)["status"] == "queued"


def test_recover_stuck_jobs(db):
    db.enqueue("https://www.instagram.com/reel/EEE/")
    db.claim_next(T0)
    db.set_status(1, "transcribing")
    assert db.recover_stuck() == 1
    job = db.job(1)
    assert job["status"] == "queued" and job["attempts"] == 1


def test_index_run_and_feedback(db, tmp_path):
    """index_run reads a real pipeline run produced with fakes."""
    import test_pipeline as tp
    from thejudge.llm.fake import FakeBackend
    from thejudge.pipeline import run_url

    cfg = {"paths": {"data_dir": str(tmp_path / "data"), "jobs_dir": str(tmp_path / "data" / "jobs"),
                     "cookies_file": ""}, "fetch": {"video_retention_days": 0}, "perception": {}}
    result = run_url(tp.URL, cfg, deps=tp.deps_with(FakeBackend([tp.EXTRACT, tp.ANALYSIS])))
    job_id, _ = db.enqueue(tp.URL)
    rid = db.index_run(job_id, result.job_dir, result.report_path)
    row = db.latest_reports()[0]
    assert row["id"] == rid and row["verdict"] == "skip" and row["relevance"] == 2
    assert "stock market" in row["transcript"] and "day-trader-skill" in row["ocr"]
    ents = {(r["kind"], r["value"]) for r in db.conn.execute("SELECT kind, value FROM entities")}
    assert ("repo", "keschincariol/day-trader-skill") in ents
    db.add_feedback(job_id, "down", "not my field")
    with pytest.raises(ValueError):
        db.add_feedback(job_id, "meh")
