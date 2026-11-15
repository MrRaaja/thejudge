"""SQLite store: jobs (the queue), reports, entities, tags, feedback.

stdlib sqlite3, WAL mode, so the web process can read while the worker writes.
Schema changes go through MIGRATIONS (PRAGMA user_version). Each run's full artifacts
(transcript, OCR, frames, analysis JSON, log) stay in data/jobs/<run_id>/.
The transcript and OCR text are also copied into `reports` for re-analysis and search.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from thejudge.ingest import normalize

MIGRATIONS = [
    """
    CREATE TABLE jobs (
        id              INTEGER PRIMARY KEY,
        key             TEXT NOT NULL UNIQUE,        -- dedupe key, e.g. instagram:DfmYSWGidmz
        url             TEXT NOT NULL,               -- as submitted
        canonical       TEXT NOT NULL,
        platform        TEXT NOT NULL,
        status          TEXT NOT NULL DEFAULT 'queued',
        attempts        INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT,                        -- ISO UTC; NULL = now
        error           TEXT,
        source          TEXT NOT NULL DEFAULT 'cli', -- cli | whatsapp | web | share
        source_date     TEXT,                        -- when you saved it (WhatsApp message time)
        run_id          TEXT,                        -- latest data/jobs/<run_id>
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        started_at      TEXT,
        finished_at     TEXT
    );
    CREATE INDEX jobs_status ON jobs(status, next_attempt_at);

    CREATE TABLE reports (
        id              INTEGER PRIMARY KEY,
        job_id          INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        run_id          TEXT NOT NULL UNIQUE,
        path            TEXT NOT NULL,
        title           TEXT NOT NULL,
        one_line        TEXT,
        verdict         TEXT,
        reliability     INTEGER,
        relevance       INTEGER,
        usefulness      INTEGER,
        novelty         TEXT,
        effort          TEXT,
        author          TEXT,
        posted          TEXT,
        language        TEXT,
        prompt_version  TEXT,
        model           TEXT,
        analysis_json   TEXT NOT NULL,
        transcript      TEXT,
        ocr             TEXT,
        created_at      TEXT NOT NULL
    );
    CREATE INDEX reports_job ON reports(job_id, created_at);

    CREATE TABLE entities (
        report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
        kind      TEXT NOT NULL,   -- repo | repo_unverified | skill | tool | mcp
        value     TEXT NOT NULL,
        PRIMARY KEY (report_id, kind, value)
    );
    CREATE INDEX entities_value ON entities(kind, value);

    CREATE TABLE tags (
        report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
        tag       TEXT NOT NULL,
        PRIMARY KEY (report_id, tag)
    );

    CREATE TABLE feedback (
        id         INTEGER PRIMARY KEY,
        job_id     INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        kind       TEXT NOT NULL,  -- up | down | applied | didnt_work
        note       TEXT,
        created_at TEXT NOT NULL
    );

    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    """,
    # 2: Phase 4, recommendations found on GitHub by the weekly `thejudge recommend` run.
    """
    CREATE TABLE recommendations (
        id            INTEGER PRIMARY KEY,
        slug          TEXT NOT NULL UNIQUE COLLATE NOCASE,  -- owner/name on GitHub
        kind          TEXT NOT NULL DEFAULT 'other',        -- skill | mcp | plugin | tool | library | other
        url           TEXT,
        description   TEXT,
        stars         INTEGER,
        pushed_at     TEXT,
        license       TEXT,
        topics        TEXT,                                 -- JSON list
        flags         TEXT,                                 -- JSON list of {severity, message}
        matched       TEXT,                                 -- JSON list of interest terms it matched
        score         INTEGER,                              -- LLM relevance 1-10; NULL = not scored yet
        reason        TEXT,
        how_to_use    TEXT,
        security_note TEXT,
        status        TEXT NOT NULL DEFAULT 'new',          -- new | saved | dismissed
        prompt_version TEXT,
        found_at      TEXT NOT NULL,
        updated_at    TEXT NOT NULL
    );
    CREATE INDEX recommendations_status ON recommendations(status, score);
    """,
]

ACTIVE = ("fetching", "transcribing", "analyzing")
TERMINAL = ("done", "failed", "needs_cookies")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt else None


class DB:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self._migrate()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
            with self.tx() as c:  # executescript() would commit mid-transaction, so run statements one by one
                for stmt in _split_sql(sql):
                    c.execute(stmt)
                c.execute(f"PRAGMA user_version={i}")

    # ---- queue ---------------------------------------------------------------------------

    def enqueue(self, url: str, source: str = "cli", source_date: str | None = None,
                force: bool = False) -> tuple[int, bool]:
        """Add a URL. Returns (job_id, created). Duplicates return the existing job.

        ``force`` re-queues an existing job (re-analysis) unless it is running right now.
        """
        n = normalize(url)
        now = iso(utcnow())
        with self.tx() as c:
            row = c.execute("SELECT id, status, source_date FROM jobs WHERE key=?", (n.key,)).fetchone()
            if row:
                # Keep the earliest date you saved it.
                if source_date and (not row["source_date"] or source_date < row["source_date"]):
                    c.execute("UPDATE jobs SET source_date=? WHERE id=?", (source_date, row["id"]))
                if force and row["status"] not in ACTIVE:
                    c.execute("UPDATE jobs SET status='queued', attempts=0, next_attempt_at=NULL, error=NULL,"
                              " updated_at=? WHERE id=?", (now, row["id"]))
                return row["id"], False
            cur = c.execute(
                "INSERT INTO jobs (key, url, canonical, platform, source, source_date, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (n.key, url, n.canonical, n.platform, source, source_date, now, now))
            return cur.lastrowid, True

    def claim_next(self, now: datetime | None = None) -> sqlite3.Row | None:
        """Atomically take the oldest due job and mark it 'fetching'."""
        now_s = iso(now or utcnow())
        with self.tx() as c:
            row = c.execute(
                "SELECT * FROM jobs WHERE status IN ('queued','rate_limited')"
                " AND (next_attempt_at IS NULL OR next_attempt_at <= ?)"
                " ORDER BY COALESCE(next_attempt_at, created_at), id LIMIT 1", (now_s,)).fetchone()
            if row is None:
                return None
            c.execute("UPDATE jobs SET status='fetching', started_at=?, updated_at=?, error=NULL WHERE id=?",
                      (now_s, now_s, row["id"]))
            return c.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()

    def set_status(self, job_id: int, status: str, **fields) -> None:
        cols = {"status": status, "updated_at": iso(utcnow()), **fields}
        sets = ", ".join(f"{k}=?" for k in cols)
        self.conn.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*cols.values(), job_id))

    def recover_stuck(self) -> int:
        """Jobs left mid-run by a crash or restart go back to the queue (counts as an attempt)."""
        cur = self.conn.execute(
            f"UPDATE jobs SET status='queued', attempts=attempts+1, updated_at=?,"
            f" error='interrupted (worker restarted)' WHERE status IN ({','.join('?' * len(ACTIVE))})",
            (iso(utcnow()), *ACTIVE))
        return cur.rowcount

    def job(self, job_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def jobs(self, status: str | None = None, limit: int = 100) -> list[sqlite3.Row]:
        if status:
            return self.conn.execute("SELECT * FROM jobs WHERE status=? ORDER BY id DESC LIMIT ?",
                                     (status, limit)).fetchall()
        return self.conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def counts(self) -> dict[str, int]:
        return {r["status"]: r["n"] for r in
                self.conn.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}

    # ---- meta (queue pause after a rate limit) -------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str | None) -> None:
        if value is None:
            self.conn.execute("DELETE FROM meta WHERE key=?", (key,))
        else:
            self.conn.execute("INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=?",
                              (key, value, value))

    # ---- reports -------------------------------------------------------------------------

    def analyses_since(self, since: datetime) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM reports WHERE created_at >= ?",
                                 (iso(since),)).fetchone()[0]

    def index_run(self, job_id: int, run_dir: Path, report_path: Path) -> int:
        """Store a finished run's analysis, entities, tags and text from its artifacts."""
        saved = json.loads((run_dir / "analysis.json").read_text(encoding="utf-8"))
        a = saved["analysis"]
        fetched = _read_json(run_dir / "fetched.json")
        perception = _read_json(run_dir / "perception.json")
        from thejudge.report import read_frontmatter

        front = read_frontmatter(report_path) if report_path.exists() else {}
        transcript = "\n".join(s["text"].strip() for s in perception.get("segments", []))
        ocr = "\n".join(t for f in perception.get("frames", []) for t in (f.get("ocr"), f.get("ocr_extra")) if t)
        with self.tx() as c:
            c.execute("DELETE FROM reports WHERE run_id=?", (run_dir.name,))
            cur = c.execute(
                "INSERT INTO reports (job_id, run_id, path, title, one_line, verdict, reliability, relevance,"
                " usefulness, novelty, effort, author, posted, language, prompt_version, model, analysis_json,"
                " transcript, ocr, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, run_dir.name, str(report_path), a["title"], a["one_line_summary"], a["verdict"],
                 a["reliability_score"], a["relevance_score"], a["usefulness_score"], a["novelty"],
                 a["effort_to_apply"], fetched.get("uploader"), fetched.get("upload_date"),
                 perception.get("language"), saved.get("prompt_version"), saved.get("model"),
                 json.dumps(a, ensure_ascii=False), transcript, ocr, iso(utcnow())))
            rid = cur.lastrowid
            ents = [("repo", r) for r in front.get("repos", a["entities"]["repos"])]
            ents += [("repo_unverified", r) for r in front.get("repos_unverified", [])]
            ents += [("skill", s) for s in a["entities"]["skills"]]
            ents += [("tool", t) for t in a["entities"]["tools"]]
            ents += [("mcp", m) for m in a["entities"]["mcps"]]
            c.executemany("INSERT OR IGNORE INTO entities VALUES (?,?,?)", [(rid, k, v) for k, v in ents])
            c.executemany("INSERT OR IGNORE INTO tags VALUES (?,?)", [(rid, t.lower()) for t in a["tags"]])
        return rid

    def latest_reports(self, limit: int = 100) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT r.*, j.canonical, j.source, j.source_date FROM reports r JOIN jobs j ON j.id=r.job_id"
            " WHERE r.id IN (SELECT MAX(id) FROM reports GROUP BY job_id) ORDER BY r.id DESC LIMIT ?",
            (limit,)).fetchall()

    SORTABLE = {"date": "COALESCE(j.source_date, j.created_at)", "processed": "r.created_at",
                "reliability": "r.reliability", "relevance": "r.relevance", "usefulness": "r.usefulness",
                "title": "r.title"}

    def search_reports(self, q: str = "", verdict: str = "", tag: str = "", sort: str = "processed",
                       desc: bool = True, limit: int = 300) -> list[sqlite3.Row]:
        """Latest report per job, filtered and sorted for the dashboard table."""
        where, params = ["r.id IN (SELECT MAX(id) FROM reports GROUP BY job_id)"], []
        if verdict:
            where.append("r.verdict = ?")
            params.append(verdict)
        if tag:
            where.append("EXISTS (SELECT 1 FROM tags t WHERE t.report_id = r.id AND t.tag = ?)")
            params.append(tag.lower())
        if q:
            like = f"%{q}%"
            where.append("(r.title LIKE ? OR r.one_line LIKE ? OR r.author LIKE ? OR r.transcript LIKE ?"
                         " OR r.ocr LIKE ? OR EXISTS (SELECT 1 FROM entities e WHERE e.report_id = r.id"
                         " AND e.value LIKE ?) OR EXISTS (SELECT 1 FROM tags t WHERE t.report_id = r.id"
                         " AND t.tag LIKE ?))")
            params += [like] * 7
        order = self.SORTABLE.get(sort, "r.created_at")
        sql = (f"SELECT r.*, j.canonical, j.platform, j.source, j.source_date, j.created_at AS queued_at,"
               f" (SELECT GROUP_CONCAT(tag, ',') FROM tags t WHERE t.report_id = r.id) AS tag_list,"
               f" (SELECT GROUP_CONCAT(DISTINCT kind) FROM feedback f WHERE f.job_id = r.job_id) AS feedback_kinds"
               f" FROM reports r JOIN jobs j ON j.id = r.job_id WHERE {' AND '.join(where)}"
               f" ORDER BY {order} {'DESC' if desc else 'ASC'}, r.id DESC LIMIT ?")
        return self.conn.execute(sql, (*params, limit)).fetchall()

    def all_tags(self) -> list[tuple[str, int]]:
        return [(r["tag"], r["n"]) for r in self.conn.execute(
            "SELECT tag, COUNT(*) n FROM tags WHERE report_id IN (SELECT MAX(id) FROM reports GROUP BY job_id)"
            " GROUP BY tag ORDER BY n DESC, tag LIMIT 60")]

    def reports_for_job(self, job_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM reports WHERE job_id=? ORDER BY id DESC", (job_id,)).fetchall()

    def report(self, report_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()

    def feedback_for_job(self, job_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM feedback WHERE job_id=? ORDER BY id DESC", (job_id,)).fetchall()

    def active_jobs(self, recent: int = 8) -> list[sqlite3.Row]:
        """Everything not done, plus the most recently finished few, for the live queue panel."""
        return self.conn.execute(
            "SELECT * FROM jobs WHERE status != 'done' OR id IN"
            " (SELECT id FROM jobs WHERE status='done' ORDER BY finished_at DESC LIMIT ?)"
            " ORDER BY CASE WHEN status IN ('fetching','transcribing','analyzing') THEN 0"
            " WHEN status IN ('queued','rate_limited') THEN 1 WHEN status='done' THEN 3 ELSE 2 END,"
            " COALESCE(finished_at, created_at) DESC LIMIT 60", (recent,)).fetchall()

    def add_feedback(self, job_id: int, kind: str, note: str | None = None) -> None:
        if kind not in ("up", "down", "applied", "didnt_work"):
            raise ValueError(f"unknown feedback kind {kind!r}")
        self.conn.execute("INSERT INTO feedback (job_id, kind, note, created_at) VALUES (?,?,?,?)",
                          (job_id, kind, note, iso(utcnow())))

    # ---- interests and recommendations (Phase 4) -------------------------------------------

    def interest_rows(self) -> list[dict]:
        """Latest report per job with its tags, entities and feedback kinds, for the interest model."""
        out = []
        for r in self.latest_reports(limit=100000):
            terms = [t["tag"] for t in self.conn.execute("SELECT tag FROM tags WHERE report_id=?", (r["id"],))]
            ents = [(e["kind"], e["value"]) for e in self.conn.execute(
                "SELECT kind, value FROM entities WHERE report_id=?", (r["id"],))]
            fb = [f["kind"] for f in self.conn.execute("SELECT kind FROM feedback WHERE job_id=?", (r["job_id"],))]
            out.append({"report_id": r["id"], "job_id": r["job_id"], "title": r["title"], "verdict": r["verdict"],
                        "relevance": r["relevance"], "usefulness": r["usefulness"], "tags": terms,
                        "entities": ents, "feedback": fb})
        return out

    def known_repo_slugs(self) -> set[str]:
        """Repos already mentioned in a report or already recommended (any status), lowercased."""
        rows = self.conn.execute("SELECT value FROM entities WHERE kind IN ('repo','repo_unverified')"
                                 " UNION SELECT slug FROM recommendations").fetchall()
        return {r[0].lower() for r in rows}

    def upsert_recommendation(self, rec: dict) -> int:
        """Insert or refresh by slug. Never touches the user's status (saved/dismissed)."""
        now = iso(utcnow())
        cols = ["kind", "url", "description", "stars", "pushed_at", "license", "topics", "flags", "matched",
                "score", "reason", "how_to_use", "security_note", "prompt_version"]
        vals = [rec.get(c) for c in cols]
        for i, c in enumerate(cols):
            if c in ("topics", "flags", "matched") and not isinstance(vals[i], (str, type(None))):
                vals[i] = json.dumps(vals[i], ensure_ascii=False)
        with self.tx() as c:
            row = c.execute("SELECT id FROM recommendations WHERE slug=?", (rec["slug"],)).fetchone()
            if row:
                c.execute(f"UPDATE recommendations SET {', '.join(f'{k}=?' for k in cols)}, updated_at=? WHERE id=?",
                          (*vals, now, row["id"]))
                return row["id"]
            cur = c.execute(f"INSERT INTO recommendations (slug, {', '.join(cols)}, found_at, updated_at)"
                            f" VALUES (?, {', '.join('?' * len(cols))}, ?, ?)", (rec["slug"], *vals, now, now))
            return cur.lastrowid

    def recommendations(self, status: str | None = None, min_score: int | None = None,
                        limit: int = 200) -> list[sqlite3.Row]:
        where, params = [], []
        if status:
            where.append("status=?")
            params.append(status)
        if min_score is not None:
            where.append("score >= ?")
            params.append(min_score)
        sql = "SELECT * FROM recommendations" + (f" WHERE {' AND '.join(where)}" if where else "")
        sql += " ORDER BY score IS NULL, score DESC, stars DESC LIMIT ?"
        return self.conn.execute(sql, (*params, limit)).fetchall()

    def recommendation(self, rec_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM recommendations WHERE id=?", (rec_id,)).fetchone()

    def set_recommendation_status(self, rec_id: int, status: str) -> None:
        if status not in ("new", "saved", "dismissed"):
            raise ValueError(f"unknown recommendation status {status!r}")
        self.conn.execute("UPDATE recommendations SET status=?, updated_at=? WHERE id=?",
                          (status, iso(utcnow()), rec_id))


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _split_sql(script: str) -> list[str]:
    """Statements of a migration. `--` comments are dropped first (they may contain ';').
    Migrations must not put '--' or ';' inside string literals."""
    no_comments = "\n".join(line.split("--", 1)[0] for line in script.splitlines())
    return [s.strip() for s in no_comments.split(";") if s.strip()]


def window_start(hours: float, now: datetime | None = None) -> datetime:
    return (now or utcnow()) - timedelta(hours=hours)
