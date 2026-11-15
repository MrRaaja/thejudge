"""thejudge command line.

  thejudge add <url>... [--force]              queue URLs (duplicates are skipped)
  thejudge import whatsapp <export.txt|.zip>   queue every video link in a chat export
  thejudge queue [--status S]                  show the queue
  thejudge worker [--once]                     process the queue (systemd runs this)
  thejudge run <url> [--cookies f]             queue one URL and process it right now
  thejudge requeue <job_id>... | --status S    put jobs back in the queue
  thejudge feedback <job_id> up|down|applied|didnt_work [--note ...]
  thejudge render <run_id>                     rebuild a report from saved artifacts
  thejudge reindex                             load finished runs from data/jobs into the DB
  thejudge web [--host H --port P]             serve the dashboard (systemd runs this)
  thejudge recommend [--dry-run] [--no-llm]    find GitHub repos for you (weekly timer runs this)
  thejudge clusters                            list groups of related reports
  thejudge llm-check <backend> | --step S      one tiny JSON call to test a backend (e.g. qwen)
  thejudge normalize <url>...                  show canonical URL and dedupe key
"""
from __future__ import annotations

import argparse
import functools
import json
import sys
from datetime import datetime
from pathlib import Path

from thejudge.config import load_config, resolve_path
from thejudge.ingest import InvalidURL, is_video_url, normalize

EXIT_TEMPFAIL = 75  # rate limited: try again later


def _cfg(args) -> dict:
    return load_config(Path(args.config) if args.config else None)


def open_db(cfg: dict):
    from thejudge.db import DB

    return DB(resolve_path(cfg["paths"]["data_dir"]) / "thejudge.sqlite")


def cmd_add(args) -> int:
    db = open_db(_cfg(args))
    code = 0
    for url in args.urls:
        if not is_video_url(url):
            print(f"skip    not an Instagram/YouTube/TikTok video URL: {url}")
            code = 1
            continue
        try:
            job_id, created = db.enqueue(url, source="cli", force=args.force)
        except InvalidURL as exc:
            print(f"skip    {exc}")
            code = 1
            continue
        print(f"{'queued ' if created else ('requeued' if args.force else 'exists ')} #{job_id} {normalize(url).key}")
    return code


def cmd_import_whatsapp(args) -> int:
    from thejudge.ingest.whatsapp import parse_export

    result = parse_export(Path(args.file))
    links = result.video_links
    if args.since:
        since = datetime.fromisoformat(args.since)
        links = [link for link in links if link.when is None or link.when >= since]
    print(f"{result.messages} messages, {result.links_total} links: "
          f"{len(result.video_links)} unique video links, {result.other_links} other links ignored")
    db = open_db(_cfg(args))
    if args.dry_run:
        known = {r["key"] for r in db.conn.execute("SELECT key FROM jobs")}
        for link in links:
            when = f"{link.when:%Y-%m-%d %H:%M}" if link.when else "????-??-?? ??:??"
            print(f"  {when}  {link.key}{'  (already known)' if link.key in known else ''}")
        print(f"dry run: {sum(link.key not in known for link in links)} would be queued")
        return 0
    new = dup = 0
    for link in links:
        _, created = db.enqueue(link.url, source="whatsapp",
                                source_date=link.when.isoformat(timespec="minutes") if link.when else None)
        new += created
        dup += not created
    print(f"queued {new} new, {dup} already known")
    return 0


def cmd_queue(args) -> int:
    db = open_db(_cfg(args))
    counts = db.counts()
    print("  ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "queue is empty")
    paused = db.get_meta("paused_until")
    if paused:
        print(f"paused until {paused} (rate limit)")
    for j in db.jobs(status=args.status, limit=args.limit):
        extra = f" next {j['next_attempt_at']}" if j["next_attempt_at"] and j["status"] != "done" else ""
        err = f"  ! {j['error'][:80]}" if j["error"] and j["status"] != "done" else ""
        print(f"#{j['id']:<5} {j['status']:<13} try {j['attempts']}  {j['canonical']}{extra}{err}")
    return 0


def cmd_worker(args) -> int:
    from thejudge.worker import Worker

    cfg = _cfg(args)
    worker = Worker(open_db(cfg), cfg)
    if args.once:
        outcome = worker.run_once()
        print(outcome or "nothing to do (queue empty, paused or over quota)")
        return 0
    worker.loop()
    return 0


def cmd_run(args) -> int:
    from thejudge.pipeline import run_url
    from thejudge.worker import Worker

    cfg = _cfg(args)
    db = open_db(cfg)
    job_id, _ = db.enqueue(args.url, source="cli", force=True)
    run = functools.partial(run_url, cookies=Path(args.cookies)) if args.cookies else run_url
    job = db.job(job_id)
    if job["status"] in ("fetching", "transcribing", "analyzing"):
        print(f"job #{job_id} is already running in the worker")
        return 1
    outcome = Worker(db, cfg, run=run).process(job)
    job = db.job(job_id)
    print(f"\njob #{job_id}: {outcome}")
    if outcome == "done":
        report = db.conn.execute("SELECT path FROM reports WHERE job_id=? ORDER BY id DESC LIMIT 1",
                                 (job_id,)).fetchone()
        print(f"report: {report['path']}")
        return 0
    print(f"error: {job['error']}")
    if outcome == "needs_cookies":
        print("Instagram wants a login. Export cookies.txt and pass --cookies, or set paths.cookies_file.")
    return EXIT_TEMPFAIL if outcome == "rate_limited" else 1


def cmd_requeue(args) -> int:
    db = open_db(_cfg(args))
    ids = [int(i) for i in args.job_ids]
    if args.status:
        ids += [j["id"] for j in db.jobs(status=args.status, limit=10000)]
    for job_id in ids:
        job = db.job(job_id)
        if job is None:
            print(f"#{job_id}: no such job")
            continue
        db.enqueue(job["canonical"], force=True)
        print(f"#{job_id}: queued")
    return 0


def cmd_feedback(args) -> int:
    db = open_db(_cfg(args))
    db.add_feedback(args.job_id, args.kind, args.note)
    print(f"#{args.job_id}: {args.kind}")
    return 0


def cmd_render(args) -> int:
    from thejudge.pipeline import rerender

    cfg = _cfg(args)
    print(f"report: {rerender(resolve_path(cfg['paths']['jobs_dir']) / args.run_id, cfg)}")
    return 0


def cmd_reindex(args) -> int:
    cfg = _cfg(args)
    db = open_db(cfg)
    n = 0
    for job_file in sorted(resolve_path(cfg["paths"]["jobs_dir"]).glob("*/job.json")):
        job = json.loads(job_file.read_text(encoding="utf-8"))
        if job.get("status") != "done" or not job.get("report"):
            continue
        job_id, _ = db.enqueue(job["canonical"], source="cli")
        db.set_status(job_id, "done", run_id=job_file.parent.name, finished_at=job.get("updated"))
        db.index_run(job_id, job_file.parent, Path(job["report"]))
        n += 1
        print(f"#{job_id} {job_file.parent.name}")
    print(f"indexed {n} run(s)")
    return 0


def cmd_recommend(args) -> int:
    from thejudge.recommend import run_recommend

    cfg = _cfg(args)
    s = run_recommend(open_db(cfg), cfg, use_llm=not args.no_llm, dry_run=args.dry_run,
                      echo=lambda m: print(f"  {m}", flush=True))
    print(f"{s.status}: {s.candidates} candidates, {s.checked} checked, {s.scored} scored, {s.stored} stored")
    for note in s.notes:
        print(f"  ! {note}")
    if s.run_dir:
        print(f"  prompt and result: {s.run_dir}")
    return EXIT_TEMPFAIL if s.status == "rate_limited" else (1 if s.status == "llm_failed" else 0)


def cmd_clusters(args) -> int:
    from thejudge.recommend.clusters import find_clusters

    clusters = find_clusters(open_db(_cfg(args)).interest_rows())
    if not clusters:
        print("no clusters yet (needs at least two related reports)")
    for c in clusters:
        print(f"{c.label}  ({len(c.reports)} reports)")
        for r in c.reports:
            print(f"   #{r['job_id']:<5} {r['title']}")
    return 0


def cmd_llm_check(args) -> int:
    """One tiny tool-less JSON call, to check that a backend (the Qwen server) answers correctly."""
    import tempfile

    from pydantic import BaseModel

    from thejudge.llm import LLMError, build_backend
    from thejudge.llm.structured import call_validated

    class Check(BaseModel):
        ok: bool
        language: str
        sum: int

    cfg = _cfg(args)
    llm = cfg.get("llm", {})
    name = args.backend or llm.get("steps", {}).get(args.step, llm.get("default", "claude"))
    try:
        backend = build_backend(name, cfg)
    except (KeyError, RuntimeError, ValueError) as exc:
        print(f"{name}: {exc}", file=sys.stderr)
        return 2
    jobs_dir = resolve_path(cfg["paths"]["jobs_dir"])
    jobs_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="llm-check-", dir=jobs_dir) as tmp:
        try:
            data, res = call_validated(
                backend, Check, system="You answer with JSON only.",
                prompt='Set ok to true, language to the language of the word "shalom" written in English, '
                       "and sum to 17 + 25.", workdir=Path(tmp))
        except LLMError as exc:
            print(f"{name}: FAILED: {exc}", file=sys.stderr)
            return 1
    good = data.ok and data.sum == 42
    print(f"{name} ({res.backend}, model {res.model}): {'OK' if good else 'answered, but wrong'} "
          f"in {res.duration_seconds:.1f}s -> {data.model_dump()}"
          + (f" [json_mode {res.raw['json_mode']}]" if res.raw.get("json_mode") else ""))
    return 0 if good else 1


def cmd_web(args) -> int:
    import uvicorn

    from thejudge.web.app import create_app

    cfg = _cfg(args)
    web = cfg.get("web", {})
    host, port = args.host or web.get("host", "127.0.0.1"), int(args.port or web.get("port", 8770))
    uvicorn.run(create_app(cfg), host=host, port=port, proxy_headers=False, server_header=False,
                log_level="info", access_log=bool(web.get("access_log", False)))
    return 0


def cmd_normalize(args) -> int:
    code = 0
    for url in args.urls:
        try:
            n = normalize(url)
            print(f"{n.key}\t{n.canonical}")
        except InvalidURL as exc:
            print(f"invalid\t{exc}")
            code = 1
    return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="thejudge")
    ap.add_argument("--config", help="path to config.toml (default: config/config.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add", help="queue URLs")
    p.add_argument("urls", nargs="+")
    p.add_argument("--force", action="store_true", help="re-queue URLs already processed")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("import", help="bulk import")
    isub = p.add_subparsers(dest="what", required=True)
    w = isub.add_parser("whatsapp", help="WhatsApp 'Export chat' .txt or .zip")
    w.add_argument("file")
    w.add_argument("--dry-run", action="store_true", help="list what would be queued")
    w.add_argument("--since", help="only links saved on/after YYYY-MM-DD")
    w.set_defaults(func=cmd_import_whatsapp)

    p = sub.add_parser("queue", help="show the queue")
    p.add_argument("--status")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_queue)

    p = sub.add_parser("worker", help="process the queue")
    p.add_argument("--once", action="store_true", help="process at most one job and exit")
    p.set_defaults(func=cmd_worker)

    p = sub.add_parser("run", help="queue one URL and process it now")
    p.add_argument("url")
    p.add_argument("--cookies", help="Netscape cookies.txt for Instagram")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("requeue", help="put jobs back in the queue")
    p.add_argument("job_ids", nargs="*")
    p.add_argument("--status", help="requeue every job with this status, e.g. needs_cookies")
    p.set_defaults(func=cmd_requeue)

    p = sub.add_parser("feedback", help="record your feedback on a job")
    p.add_argument("job_id", type=int)
    p.add_argument("kind", choices=["up", "down", "applied", "didnt_work"])
    p.add_argument("--note")
    p.set_defaults(func=cmd_feedback)

    p = sub.add_parser("render", help="rebuild a report from saved artifacts (no LLM calls)")
    p.add_argument("run_id")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("reindex", help="load finished runs from data/jobs into the DB")
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser("recommend", help="find GitHub repos that suit you")
    p.add_argument("--dry-run", action="store_true", help="search and check, but store nothing and skip the LLM")
    p.add_argument("--no-llm", action="store_true", help="store candidates unscored (no Claude call)")
    p.set_defaults(func=cmd_recommend)

    p = sub.add_parser("clusters", help="list groups of related reports")
    p.set_defaults(func=cmd_clusters)

    p = sub.add_parser("llm-check", help="test one LLM backend with a tiny JSON call")
    p.add_argument("backend", nargs="?", help="backend name from [llm.backends], e.g. qwen")
    p.add_argument("--step", default="extract", help="or: the backend this step uses (default extract)")
    p.set_defaults(func=cmd_llm_check)

    p = sub.add_parser("web", help="serve the dashboard")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("normalize", help="print canonical URL and dedupe key")
    p.add_argument("urls", nargs="+")
    p.set_defaults(func=cmd_normalize)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
