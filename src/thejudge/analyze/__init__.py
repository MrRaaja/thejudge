"""Build the analysis prompt from everything the pipeline gathered and call the LLM."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from thejudge.analyze.schema import Analysis
from thejudge.config import REPO_ROOT
from thejudge.extract import Extracted
from thejudge.llm.base import LLMBackend, LLMResult
from thejudge.llm.structured import call_validated
from thejudge.prompts import load_prompt, read_config_text, wrap_untrusted, wrap_untrusted_repo
from thejudge.verify import RepoCheck

README_IN_PROMPT = 2500


def render_verification(checks: list[RepoCheck]) -> str:
    if not checks:
        return "No GitHub repositories were identified, so nothing could be verified."
    blocks = []
    for c in checks:
        lines = [f"### {c.query}: {c.status}" + (f" ({c.note})" if c.note else "")]
        if c.slug:
            lines += [
                f"- resolved: {c.slug} {c.url or ''}",
                f"- description: {c.description}",
                f"- stars: {c.stars}, forks: {c.forks}, open issues: {c.open_issues}",
                f"- license: {c.license or 'none'}, archived: {c.archived}",
                f"- created: {c.created_at}, last push: {c.pushed_at} ({c.days_since_push} days ago)",
                f"- SKILL.md files: {c.skill_md_count}, topics: {', '.join(c.topics) or '-'}",
                "- risk flags: " + ("; ".join(f"[{f.severity}] {f.message}" for f in c.flags) or "none found"),
                wrap_untrusted_repo(c.slug, c.readme_excerpt[:README_IN_PROMPT]),
            ]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def run_analysis(
    backend: LLMBackend,
    *,
    metadata: dict,
    caption: str,
    transcript: str,
    ocr: str,
    entities: Extracted,
    checks: list[RepoCheck],
    past_reports: str,
    notes: list[str],
    workdir: Path,
    config_dir: Path | None = None,
) -> tuple[Analysis, LLMResult, str]:
    config_dir = config_dir or REPO_ROOT / "config"
    prompt = load_prompt("analyze")
    user = prompt.render(
        today=date.today().isoformat(),
        profile=read_config_text(config_dir / "profile.md"),
        my_stack=read_config_text(config_dir / "my_stack.md"),
        past_reports=past_reports or "(none yet)",
        metadata=json.dumps(metadata, ensure_ascii=False, indent=1),
        caption=wrap_untrusted("caption", caption),
        transcript=wrap_untrusted("transcript", transcript),
        ocr=wrap_untrusted("on_screen_text", ocr),
        entities=entities.model_dump_json(indent=1),
        verification=render_verification(checks),
        notes="\n".join(f"- {n}" for n in notes) or "(none)",
    )
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "analyze_prompt.txt").write_text(f"{prompt.system}\n\n=====\n\n{user}", encoding="utf-8")
    analysis, result = call_validated(backend, Analysis, system=prompt.system, prompt=user, workdir=workdir)
    return analysis, result, prompt.version
