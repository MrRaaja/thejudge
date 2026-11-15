"""Phase 4: recommendations. Find GitHub repos (skills, MCP servers, plugins, tools) that suit you.

One run (`thejudge recommend`, weekly from a systemd timer):
1. Interest model: weights for tags, entities and repo topics, from your reports' scores and verdicts,
   your feedback (Useful / Applied it / Not useful / Didn't work) and saved or dismissed
   recommendations, plus the fixed `profile_terms` from config.
2. Discovery: a few GitHub repository searches (fixed seeds + your strongest interests), filtered to
   recent, non-fork, non-archived repos with some stars, minus everything already known.
3. Checks: the best `deep_check` candidates get the same README / file-tree risk flags as the repos
   that videos mention (2 API requests each).
4. Scoring: one tool-less LLM call ranks the shortlist against your profile. README text is
   untrusted and delimited.
5. Storage: `recommendations` table. Your Save / Dismiss status is never overwritten.

Nothing is ever installed. A rate limit (GitHub or Claude) ends the run early; the next run continues.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, Field

from thejudge.config import REPO_ROOT, resolve_path
from thejudge.db import DB, iso, utcnow
from thejudge.llm.base import LLMBackend, LLMError, LLMRateLimited
from thejudge.llm.structured import call_validated
from thejudge.prompts import load_prompt, read_config_text, wrap_untrusted_repo
from thejudge.verify import GitHubClient, RateLimited, RepoCheck

DEFAULTS = {
    "seed_queries": ["topic:claude-skills", "topic:mcp-server", "topic:claude-code-plugin",
                     "claude skill SKILL.md in:readme"],
    "profile_terms": [],
    "max_queries": 8,
    "max_age_days": 180,
    "min_stars": 15,
    "deep_check": 8,
    "min_score_shown": 6,
    "readme_chars": 2500,
}
FEEDBACK_WEIGHT = {"up": 1.0, "applied": 1.5, "down": -1.0, "didnt_work": -0.5}
VERDICT_WEIGHT = {"apply_now": 0.5, "try_later": 0.25, "reference_only": 0.0, "skip": -0.25}
PROFILE_WEIGHT = 2.0
# Too generic to steer a search or to count as a shared interest.
STOP_TERMS = {
    "claude", "claude-code", "claude-ai", "anthropic", "ai", "llm", "llms", "ai-tools", "chatgpt", "openai",
    "instagram", "youtube", "tiktok", "reel", "reels", "video", "short", "hype", "clickbait", "irrelevant",
    "python", "javascript", "github", "tutorial", "productivity", "tips", "free", "open-source", "tool", "tools",
}


def norm(term: str) -> str:
    return re.sub(r"[\s_]+", "-", term.strip().lower())


# ---- 1. interest model ------------------------------------------------------------------------

def interest_terms(rows: list[dict], recs: list[dict] | None = None,
                   profile_terms: list[str] | None = None) -> dict[str, float]:
    """Term -> weight. Positive = you like things with this term, negative = you don't."""
    weights: dict[str, float] = defaultdict(float)
    for r in rows:
        w = ((r.get("relevance") or 5) + (r.get("usefulness") or 5) - 10) / 10
        w += VERDICT_WEIGHT.get(r.get("verdict") or "", 0.0)
        w += sum(FEEDBACK_WEIGHT.get(k, 0.0) for k in r.get("feedback", []))
        terms = {norm(t) for t in r.get("tags", [])}
        terms |= {norm(v.split("/")[-1]) for k, v in r.get("entities", []) if k in ("skill", "tool", "mcp", "repo")}
        for t in terms - STOP_TERMS:
            weights[t] += w
    for rec in recs or []:
        w = {"saved": 1.0, "dismissed": -0.5}.get(rec.get("status"), 0.0)
        if w:
            for t in {norm(t) for t in rec.get("topics", [])} - STOP_TERMS:
                weights[t] += w
    for t in profile_terms or []:
        weights[norm(t)] += PROFILE_WEIGHT
    return {t: round(w, 2) for t, w in weights.items() if abs(w) >= 0.05}


def top_terms(weights: dict[str, float], n: int, positive: bool = True) -> list[str]:
    items = [(t, w) for t, w in weights.items() if (w > 0 if positive else w < 0)]
    return [t for t, _ in sorted(items, key=lambda x: -abs(x[1]))[:n]]


# ---- 2. discovery -----------------------------------------------------------------------------

def build_queries(weights: dict[str, float], opts: dict, now: datetime) -> list[str]:
    """GitHub search queries: the fixed seeds, then one per strong interest (alternating claude/mcp)."""
    since = (now - timedelta(days=int(opts["max_age_days"]))).date().isoformat()
    filters = f"fork:false archived:false stars:>={int(opts['min_stars'])} pushed:>={since}"
    base = list(opts["seed_queries"])
    room = max(int(opts["max_queries"]) - len(base), 0)
    for i, term in enumerate(top_terms(weights, room)):
        words = term.replace("-", " ")
        base.append(f'"{words}" {"mcp" if i % 2 else "claude"}')
    return [f"{q} {filters}" for q in base[: int(opts["max_queries"])]]


def _words(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", s.lower()).strip() + " "


def matched_terms(item: dict, weights: dict[str, float]) -> list[str]:
    """Positive interest terms found as whole words in the repo's name, description and topics
    (hyphens, slashes and spaces all count as word breaks, so "multi-objective optimization" matches)."""
    text = _words(" ".join([item.get("full_name", ""), item.get("description") or "",
                            " ".join(item.get("topics") or [])]))
    hits = [t for t, w in weights.items() if w > 0 and _words(t) in text]
    return sorted(hits, key=lambda t: -weights[t])


def prescore(item: dict, matched: list[str], hits: int, now: datetime) -> float:
    # Stars count a little (capped at 1000+), matching your interests counts a lot.
    s = min(math.log10((item.get("stargazers_count") or 0) + 1), 3.0) + 2.5 * len(matched) + 0.5 * (hits - 1)
    pushed = item.get("pushed_at")
    if pushed and (now - datetime.fromisoformat(pushed.replace("Z", "+00:00"))).days <= 30:
        s += 1.0
    return round(s, 2)


def discover(github: GitHubClient, queries: list[str], known: set[str], weights: dict[str, float],
             now: datetime, pause: float = 1.0, sleep: Callable[[float], None] = time.sleep,
             notes: list[str] | None = None) -> list[dict]:
    """Search, dedupe, drop known repos, rank. Each returned item gets `_matched` and `_prescore`."""
    found: dict[str, dict] = {}
    hits: dict[str, int] = defaultdict(int)
    for i, q in enumerate(queries):
        if i and pause:
            sleep(pause)
        try:
            items = github.search_repos(q)
        except RateLimited:
            if notes is not None:
                notes.append(f"GitHub search rate limit after {i} of {len(queries)} queries")
            break
        for item in items:
            slug = item.get("full_name", "")
            if not slug or slug.lower() in known or item.get("fork") or item.get("archived"):
                continue
            found.setdefault(slug.lower(), item)
            hits[slug.lower()] += 1
    out = []
    for key, item in found.items():
        m = matched_terms(item, weights)
        out.append({**item, "_matched": m, "_prescore": prescore(item, m, hits[key], now)})
    return sorted(out, key=lambda x: -x["_prescore"])


def guess_kind(check: RepoCheck) -> str:
    text = f"{check.slug} {' '.join(check.topics)}".lower()
    if "mcp" in text:
        return "mcp"
    if check.skill_md_count or "skill" in text:
        return "skill"
    if "plugin" in text:
        return "plugin"
    return "tool"


# ---- 4. LLM scoring ---------------------------------------------------------------------------

class RecItem(BaseModel):
    slug: str = Field(description="owner/name exactly as given in the shortlist")
    kind: Literal["skill", "mcp", "plugin", "tool", "library", "other"]
    relevance_score: int = Field(ge=1, le=10)
    reason: str = Field(description="Why it does or does not fit this user, in one or two sentences")
    how_to_use: str = Field(description="One or two concrete sentences, starting with what to review first")
    security_note: str


class RecBatch(BaseModel):
    items: list[RecItem]


def render_facts(check: RepoCheck) -> str:
    flags = "; ".join(f"[{f.severity}] {f.message}" for f in check.flags) or "none"
    return (f"stars {check.stars}, forks {check.forks}, license {check.license or 'none'}, "
            f"last push {check.days_since_push} days ago, created {(check.created_at or '?')[:10]}, "
            f"archived {check.archived}, SKILL.md files {check.skill_md_count}, topics {', '.join(check.topics) or '-'}\n"
            f"risk flags: {flags}")


def render_shortlist(checks: list[RepoCheck], readme_chars: int) -> str:
    parts = []
    for c in checks:
        parts.append(f"### {c.slug}\n{c.url}\ndescription (untrusted): {c.description[:300]!r}\n"
                     f"facts (fetched by The Judge): {render_facts(c)}\n"
                     f"{wrap_untrusted_repo(c.slug, c.readme_excerpt[:readme_chars])}")
    return "\n\n".join(parts)


def score_shortlist(backend: LLMBackend, checks: list[RepoCheck], weights: dict[str, float], workdir: Path,
                    readme_chars: int, config_dir: Path | None = None) -> tuple[dict[str, RecItem], str]:
    config_dir = config_dir or REPO_ROOT / "config"
    prompt = load_prompt("recommend")
    liked = ", ".join(f"{t} ({weights[t]:+})" for t in top_terms(weights, 12)) or "(none yet)"
    disliked = ", ".join(f"{t} ({weights[t]:+})" for t in top_terms(weights, 6, positive=False)) or "(none yet)"
    user = prompt.render(today=date.today().isoformat(), profile=read_config_text(config_dir / "profile.md"),
                         my_stack=read_config_text(config_dir / "my_stack.md"),
                         interests=f"liked: {liked}\ndisliked: {disliked}",
                         shortlist=render_shortlist(checks, readme_chars))
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "recommend_prompt.txt").write_text(f"{prompt.system}\n\n=====\n\n{user}", encoding="utf-8")
    batch, _ = call_validated(backend, RecBatch, system=prompt.system, prompt=user, workdir=workdir)
    allowed = {c.slug.lower() for c in checks}
    items = {i.slug.lower(): i for i in batch.items if i.slug.lower() in allowed}  # ignore invented slugs
    (workdir / "recommend.json").write_text(
        json.dumps({k: v.model_dump() for k, v in items.items()}, ensure_ascii=False, indent=1), encoding="utf-8")
    return items, prompt.version


# ---- the run ----------------------------------------------------------------------------------

@dataclass
class RecommendSummary:
    status: str = "ok"            # ok | rate_limited | llm_failed | nothing_found | dry_run
    queries: list[str] = field(default_factory=list)
    candidates: int = 0
    checked: int = 0
    scored: int = 0
    stored: int = 0
    shortlist: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    run_dir: str = ""


def options(cfg: dict) -> dict:
    return {**DEFAULTS, **cfg.get("recommend", {})}


def run_recommend(db: DB, cfg: dict, *, github: GitHubClient | None = None, backend: LLMBackend | None = None,
                  now: datetime | None = None, use_llm: bool = True, dry_run: bool = False,
                  pause: float | None = None, sleep: Callable[[float], None] = time.sleep,
                  echo: Callable[[str], None] = lambda m: None) -> RecommendSummary:
    opts = options(cfg)
    now = now or utcnow()
    summary = RecommendSummary()
    rec_rows = [{"status": r["status"], "topics": json.loads(r["topics"] or "[]")} for r in db.recommendations(limit=10000)]
    weights = interest_terms(db.interest_rows(), rec_rows, opts["profile_terms"])
    echo(f"interests: {', '.join(top_terms(weights, 8)) or '(none yet)'}")

    if github is None:
        github = GitHubClient(cfg.get("github", {}).get("api_base", "https://api.github.com"), now=now)
    if pause is None:  # unauthenticated search allows 10 per minute: space them out
        pause = 1.0 if "authorization" in github.client.headers else 6.5
    summary.queries = build_queries(weights, opts, now)
    items = discover(github, summary.queries, db.known_repo_slugs(), weights, now, pause, sleep, summary.notes)
    summary.candidates = len(items)
    echo(f"{len(summary.queries)} searches, {len(items)} new candidates")

    # Earlier finds that never got scored (rate limit, LLM failure) are re-checked first.
    retry = [r for r in db.recommendations(status="new", limit=1000) if r["score"] is None]
    shortlist: list[tuple[RepoCheck, list[str]]] = []
    for r in retry[: int(opts["deep_check"])]:
        owner, _, name = r["slug"].partition("/")
        c = github.check(owner, name)
        if c.status == "rate_limited":
            summary.notes.append("GitHub rate limit while re-checking earlier finds")
            break
        if c.status in ("found", "found_by_search"):
            shortlist.append((c, json.loads(r["matched"] or "[]")))
    for item in items:
        if len(shortlist) >= int(opts["deep_check"]):
            break
        c = github.check_found(item)
        if c.status == "rate_limited":
            summary.notes.append("GitHub rate limit during checks; the next run continues")
            break
        if c.status == "found":
            shortlist.append((c, item["_matched"]))
    summary.checked = len(shortlist)
    summary.shortlist = [c.slug for c, _ in shortlist]
    echo(f"checked {len(shortlist)}: {', '.join(summary.shortlist)}")
    if not shortlist:
        summary.status = "nothing_found"
        db.set_meta("recommend_last_run", f"{iso(now)} {summary.status}")
        return summary
    if dry_run:
        summary.status = "dry_run"
        return summary

    scored: dict[str, RecItem] = {}
    version = None
    if use_llm:
        workdir = resolve_path(cfg["paths"]["jobs_dir"]) / f"recommend-{now:%Y%m%d-%H%M%S}"
        summary.run_dir = str(workdir)
        from thejudge.llm import backend_for_step

        try:
            scored, version = score_shortlist(backend or backend_for_step("recommend", cfg), [c for c, _ in shortlist],
                                              weights, workdir, int(opts["readme_chars"]))
        except LLMRateLimited as exc:
            summary.status = "rate_limited"
            summary.notes.append(f"Claude rate limit: {str(exc)[:160]}; stored unscored, the next run scores them")
        except LLMError as exc:
            summary.status = "llm_failed"
            summary.notes.append(f"LLM call failed: {str(exc)[:200]}")
    summary.scored = len(scored)

    for c, matched in shortlist:
        s = scored.get(c.slug.lower())
        db.upsert_recommendation({
            "slug": c.slug, "kind": s.kind if s else guess_kind(c), "url": c.url, "description": c.description,
            "stars": c.stars, "pushed_at": c.pushed_at, "license": c.license, "topics": c.topics,
            "flags": [{"severity": f.severity, "message": f.message} for f in c.flags], "matched": matched,
            "score": s.relevance_score if s else None, "reason": s.reason if s else None,
            "how_to_use": s.how_to_use if s else None, "security_note": s.security_note if s else None,
            "prompt_version": version if s else None,
        })
        summary.stored += 1
    db.set_meta("recommend_last_run", f"{iso(now)} {summary.status}")
    return summary


def last_run(db: DB) -> tuple[str | None, str | None]:
    value = db.get_meta("recommend_last_run")
    if not value:
        return None, None
    when, _, status = value.partition(" ")
    return when, status


__all__ = ["run_recommend", "interest_terms", "build_queries", "discover", "RecommendSummary", "options",
           "last_run", "STOP_TERMS", "norm", "top_terms"]
