"""Render a self-contained .md report (YAML frontmatter + readable sections)."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import yaml

from thejudge.analyze.schema import Analysis
from thejudge.perception.base import Perception
from thejudge.verify import RepoCheck

VERDICT_LABEL = {
    "apply_now": "Apply now", "try_later": "Try later",
    "reference_only": "Reference only", "skip": "Skip",
}
STATUS_ICON = {"verified": "✅", "unverified": "❔", "false": "❌", "outdated": "⌛"}


def slugify(text: str, limit: int = 50) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s[:limit].rstrip("-")) or "video"


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_report(
    *,
    analysis: Analysis,
    job_id: str,
    source_url: str,
    platform: str,
    fetched: dict,
    perception: Perception,
    checks: list[RepoCheck],
    commands: list[str],
    prompt_versions: dict[str, str],
    models: dict[str, str],
    processed_at: datetime,
) -> str:
    a = analysis
    # Only repos GitHub confirmed go in `repos`; anything else the model named is kept apart.
    verified = [c.slug for c in checks if c.slug and c.status in ("found", "found_by_search")]
    known = {s.lower() for s in verified} | {c.query.lower() for c in checks}
    unverified = [r for r in a.entities.repos if r.lower() not in known]
    front = {
        "title": a.title,
        "source_url": source_url,
        "platform": platform,
        "author": fetched.get("uploader") or None,
        "posted": _fmt_date(fetched.get("upload_date")),
        "processed": processed_at.isoformat(timespec="seconds"),
        "duration_seconds": round(perception.duration_seconds) if perception.duration_seconds else None,
        "language": perception.language,
        "verdict": a.verdict,
        "reliability": a.reliability_score,
        "relevance": a.relevance_score,
        "usefulness": a.usefulness_score,
        "novelty": a.novelty,
        "effort": a.effort_to_apply,
        "tags": a.tags,
        "repos": verified,
        "repos_unverified": unverified,
        "skills": a.entities.skills,
        "job_id": job_id,
        "prompt_versions": prompt_versions,
        "models": models,
    }
    out = ["---", yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=1000).strip(), "---", ""]
    out += [f"# {a.title}", "", f"> {a.one_line_summary}", ""]
    out += [
        f"**Verdict: {VERDICT_LABEL[a.verdict]}** · Effort to apply: {a.effort_to_apply} · Novelty: {a.novelty}",
        "",
        "| Reliability | Relevance | Usefulness |",
        "|:-:|:-:|:-:|",
        f"| **{a.reliability_score}**/10 | **{a.relevance_score}**/10 | **{a.usefulness_score}**/10 |",
        "",
        f"Source: <{source_url}>" + (f" · by {fetched['uploader']}" if fetched.get("uploader") else "")
        + (f" · posted {front['posted']}" if front["posted"] else ""),
        "",
        "## Summary", "",
        *[f"- {b}" for b in a.summary], "",
        "## Reliability check", "",
        f"**{a.reliability_score}/10**: {a.reliability_reason}", "",
    ]
    if a.claims:
        out += ["| | Claim | Status | Why |", "|:-:|---|---|---|"]
        out += [f"| {STATUS_ICON[c.status]} | {_cell(c.claim)} | {c.status} | {_cell(c.reason)} |" for c in a.claims]
        out.append("")
    if a.hype_flags:
        out += ["**Hype flags**", "", *[f"- {h}" for h in a.hype_flags], ""]
    out += [
        "## Relevance to me", "", f"**{a.relevance_score}/10**: {a.relevance_reason}", "",
        "## Usefulness", "", f"**{a.usefulness_score}/10**: {a.usefulness_reason}", "",
        "## Novelty", "", f"**{a.novelty}**: {a.novelty_reason}", "",
    ]
    if a.related_reports:
        out += [*[f"- related: {r}" for r in a.related_reports], ""]
    if a.apply_steps:
        out += ["## How to apply this", "", *[f"{i}. {s}" for i, s in enumerate(a.apply_steps, 1)], ""]
    out += ["## Security notes", "", *[f"- {s}" for s in a.security_notes or ["None."]], ""]

    if checks:
        out += ["## Repositories checked", "",
                "| Repo | Status | Stars | Last push | License | Risk flags |", "|---|---|--:|---|---|---|"]
        for c in checks:
            name = f"[{c.slug}]({c.url})" if c.url else _cell(c.query)
            push = f"{c.pushed_at[:10]} ({c.days_since_push} d)" if c.pushed_at else "-"
            flags = "; ".join(f"{f.severity}: {f.message}" for f in c.flags) or "-"
            status = c.status + (f" ({c.note})" if c.note else "")
            out.append(f"| {name} | {_cell(status)} | {c.stars if c.stars is not None else '-'} | {push} "
                       f"| {c.license or '-'} | {_cell(flags)} |")
        out.append("")

    e = a.entities
    ent_lines = [f"- **{label}:** {', '.join(items)}" for label, items in
                 (("Skills", e.skills), ("Tools", e.tools), ("MCP servers", e.mcps)) if items]
    if commands:
        ent_lines.append("- **Commands shown** (do not run without reviewing):")
        ent_lines += [f"  - `{c}`" for c in commands]
    if ent_lines:
        out += ["## Mentioned", "", *ent_lines, ""]

    out += ["## Source material", ""]
    if fetched.get("description"):
        out += ["<details><summary>Caption</summary>", "", "```text", fetched["description"].strip(), "```",
                "", "</details>", ""]
    out += ["<details><summary>Transcript (" + perception.transcript_source + ")</summary>", "", "```text",
            perception.transcript_text() or "(no speech)", "```", "", "</details>", ""]
    ocr = perception.ocr_text()
    if ocr:
        out += ["<details><summary>On-screen text (OCR)</summary>", "", "```text", ocr, "```", "", "</details>", ""]
    out += ["---", f"*Generated by The Judge · job `{job_id}` · prompts "
            + ", ".join(f"{k}={v}" for k, v in prompt_versions.items()) + "*", ""]
    return "\n".join(out)


def _fmt_date(yyyymmdd: str | None) -> str | None:
    if yyyymmdd and len(yyyymmdd) == 8 and yyyymmdd.isdigit():
        return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"
    return yyyymmdd or None


def read_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    return (yaml.safe_load(m.group(1)) or {}) if m else {}


def past_reports_digest(reports_dir: Path, limit: int = 60, exclude_job: str | None = None,
                        exclude_url: str | None = None) -> str:
    """One line per earlier report, newest first, for novelty scoring.

    Reports of the same video (``exclude_url``) are left out, so re-analysing a video
    does not call it a repeat of itself.
    """
    if not reports_dir.exists():
        return ""
    lines = []
    for path in sorted(reports_dir.glob("*.md"), reverse=True):
        fm = read_frontmatter(path)
        if not fm or fm.get("job_id") == exclude_job or (exclude_url and fm.get("source_url") == exclude_url):
            continue
        lines.append(f"- {str(fm.get('processed', ''))[:10]} {fm.get('title')} [{fm.get('verdict')}] "
                     f"tags={','.join(fm.get('tags') or [])} repos={','.join(fm.get('repos') or [])}")
        if len(lines) >= limit:
            break
    return "\n".join(lines)
