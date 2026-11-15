"""Queue worker: one job at a time, inside your Claude usage limits.

- Caps: limits.max_analyses_per_hour / per_day (counted from finished reports).
- Rate limit from Claude: the whole queue pauses (every job would hit the same limit),
  with exponential backoff that resets after the next success.
- Other failures: the job retries with backoff until limits.max_attempts, then stays failed.
- needs_cookies: parked until you fix cookies and run `thejudge requeue`.
- Restart or crash mid-job: the job goes back to the queue and the attempt is counted.
"""
from __future__ import annotations

import signal
import sys
import time
from datetime import datetime, timedelta
from typing import Callable

from thejudge.db import DB, iso, utcnow, window_start
from thejudge.pipeline import JobResult, make_job_id, run_url

PAUSE_KEY = "paused_until"
STREAK_KEY = "rate_limit_streak"
MAX_PAUSE_SECONDS = 2 * 3600


class Worker:
    def __init__(self, db: DB, cfg: dict, run: Callable[..., JobResult] = run_url,
                 now: Callable[[], datetime] = utcnow, sleep: Callable[[float], None] = time.sleep,
                 echo: Callable[[str], None] | None = None):
        self.db, self.cfg, self.run, self.now, self.sleep = db, cfg, run, now, sleep
        self.echo = echo or (lambda msg: print(f"[worker] {msg}", file=sys.stderr, flush=True))
        lim = cfg.get("limits", {})
        self.per_hour = int(lim.get("max_analyses_per_hour", 6))
        self.per_day = int(lim.get("max_analyses_per_day", 40))
        self.max_attempts = int(lim.get("max_attempts", 3))
        self.backoff = float(lim.get("backoff_base_seconds", 60))
        self.stopping = False

    # ---- scheduling ------------------------------------------------------------------------

    def seconds_until_allowed(self) -> float:
        """0 when a job may start now, else how long to wait."""
        now = self.now()
        paused = self.db.get_meta(PAUSE_KEY)
        if paused:
            wait = (datetime.fromisoformat(paused) - now).total_seconds()
            if wait > 0:
                return wait
            self.db.set_meta(PAUSE_KEY, None)
        if self.db.analyses_since(window_start(1, now)) >= self.per_hour:
            return 300.0
        if self.db.analyses_since(window_start(24, now)) >= self.per_day:
            return 1800.0
        return 0.0

    # ---- one job ---------------------------------------------------------------------------

    def process(self, job) -> str:
        job_id = job["id"]
        run_id = make_job_id(job["key"], self.now())
        self.db.set_status(job_id, "fetching", run_id=run_id)
        self.echo(f"job {job_id} start {job['canonical']} (attempt {job['attempts'] + 1})")
        try:
            result = self.run(job["canonical"], self.cfg, job_id=run_id,
                              on_status=lambda s: self.db.set_status(job_id, s))
            if result.status == "done":
                self.db.index_run(job_id, result.job_dir, result.report_path)
        except Exception as exc:  # noqa: BLE001 - a bug must not kill the worker loop
            result = JobResult(job_id=run_id, status="failed", key=job["key"], job_dir=None,  # type: ignore[arg-type]
                               error=f"{type(exc).__name__}: {exc}")
        return self._settle(job, result)

    def _settle(self, job, result: JobResult) -> str:
        job_id, now = job["id"], self.now()
        attempts = job["attempts"] + 1
        if result.status == "done":
            self.db.set_meta(STREAK_KEY, None)
            self.db.set_status(job_id, "done", attempts=attempts, error=None, next_attempt_at=None,
                               finished_at=iso(now))
            self.echo(f"job {job_id} done -> {result.report_path}")
            return "done"
        if result.status == "rate_limited":
            streak = int(self.db.get_meta(STREAK_KEY) or 0) + 1
            pause = min(self.backoff * 2 ** (streak - 1), MAX_PAUSE_SECONDS)
            until = iso(now + timedelta(seconds=pause))
            self.db.set_meta(STREAK_KEY, str(streak))
            self.db.set_meta(PAUSE_KEY, until)
            # Not the job's fault: the attempt is not counted.
            self.db.set_status(job_id, "rate_limited", next_attempt_at=until, error=(result.error or "")[:500])
            self.echo(f"job {job_id} rate limited; queue paused {pause:.0f}s until {until}")
            return "rate_limited"
        if result.status == "needs_cookies":
            self.db.set_status(job_id, "needs_cookies", attempts=attempts, error=(result.error or "")[:500],
                               finished_at=iso(now))
            self.echo(f"job {job_id} needs Instagram cookies")
            return "needs_cookies"
        if attempts >= self.max_attempts:
            self.db.set_status(job_id, "failed", attempts=attempts, error=(result.error or "")[:500],
                               finished_at=iso(now))
            self.echo(f"job {job_id} failed for good after {attempts} attempts: {result.error}")
            return "failed"
        retry_at = iso(now + timedelta(seconds=self.backoff * 2 ** (attempts - 1)))
        self.db.set_status(job_id, "queued", attempts=attempts, next_attempt_at=retry_at,
                           error=(result.error or "")[:500])
        self.echo(f"job {job_id} failed (attempt {attempts}/{self.max_attempts}), retry at {retry_at}: {result.error}")
        return "retry"

    # ---- loop ------------------------------------------------------------------------------

    def run_once(self) -> str | None:
        """Process one due job if allowed. Returns its outcome, or None when idle or waiting."""
        if self.seconds_until_allowed() > 0:
            return None
        job = self.db.claim_next(self.now())
        return self.process(job) if job else None

    def loop(self, poll_seconds: float = 5.0) -> None:
        signal.signal(signal.SIGTERM, self._stop)
        signal.signal(signal.SIGINT, self._stop)
        recovered = self.db.recover_stuck()
        if recovered:
            self.echo(f"re-queued {recovered} interrupted job(s)")
        self.echo(f"started: {self.per_hour}/hour, {self.per_day}/day, {self.max_attempts} attempts")
        while not self.stopping:
            wait = self.seconds_until_allowed()
            if wait > 0:
                self.echo(f"waiting {wait:.0f}s (rate limit pause or quota cap)")
                self._nap(min(wait, 300))
                continue
            job = self.db.claim_next(self.now())
            if job is None:
                self._nap(poll_seconds)
                continue
            self.process(job)
        self.echo("stopped")

    def _nap(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self.stopping and time.monotonic() < end:
            self.sleep(min(1.0, end - time.monotonic()))

    def _stop(self, *_):
        self.stopping = True
