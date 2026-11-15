"""End-to-end pipeline with fakes: fetch, perception, LLM and GitHub are all stubbed."""
from __future__ import annotations

import json

import httpx
import pytest
import yaml
from pydantic import ValidationError

from thejudge.analyze.schema import Analysis
from thejudge.fetch import FetchError, Fetched
from thejudge.llm.base import LLMRateLimited
from thejudge.llm.fake import FakeBackend
from thejudge.perception.base import FrameText, Perception, Segment
from thejudge.pipeline import Deps, run_url
from thejudge.verify import GitHubClient

from test_verify import NOW, handler

URL = "https://www.instagram.com/reel/DfmYSWGidmz/?mdxt=MW9zeHh6Ym5jYnpsMA=="

ANALYSIS = {
    "title": "Day Trader skill pack for Claude Code",
    "one_line_summary": "A creator gives Claude Code $500 and 11 trading skills; results are unproven.",
    "summary": ["Shows the day-trader-skill repo", "Claims 11 skills", "Uses a $500 live account"],
    "claims": [
        {"claim": "The skill pack is free and open source", "status": "verified", "reason": "Repo exists"},
        {"claim": "It trades like Wall Street", "status": "unverified", "reason": "No performance data"},
    ],
    "reliability_score": 4, "reliability_reason": "Repo is real but performance claims are unbacked.",
    "hype_flags": ["Comment-for-DM engagement bait"],
    "relevance_score": 2, "relevance_reason": "Trading is outside the user's domains.",
    "usefulness_score": 3, "usefulness_reason": "Skill structure is a mild reference.",
    "novelty": "new", "novelty_reason": "No similar reports.",
    "related_reports": [],
    "effort_to_apply": "medium",
    "apply_steps": [],
    "security_notes": ["install.sh and .claude/settings.json: review before installing; touches a brokerage"],
    "entities": {"repos": ["keschincariol/day-trader-skill"], "skills": ["chart scanner"], "tools": ["Alpaca"],
                 "mcps": []},
    "tags": ["claude-skills", "trading", "hype"],
    "verdict": "skip",
}
EXTRACT = {"repos": [{"owner": "keschincariol", "name": "day-trader-skill", "evidence": "screen 00:04"}],
           "skills": ["chart scanner"], "commands": []}


@pytest.fixture
def cfg(tmp_path):
    return {
        "paths": {"data_dir": str(tmp_path / "data"), "jobs_dir": str(tmp_path / "data" / "jobs"),
                  "cookies_file": ""},
        "fetch": {"video_retention_days": 0, "max_duration_seconds": 900},
        "perception": {},
    }


def fake_fetch(url, out_dir, cookies=None, max_duration=900):
    out_dir.mkdir(parents=True, exist_ok=True)
    video = out_dir / "video.mp4"
    video.write_bytes(b"fake")
    return Fetched(video=video, info_json=out_dir / "video.info.json", title="Video by msbintel",
                   description='Comment "REPLAY" and I\'ll DM you the free skill pack', uploader="MSB Intel",
                   upload_date="20261111", webpage_url=url, extractor="Instagram", hashtags=["claude"])


def fake_perceive(video, workdir, cfg):
    return Perception(backend="watchskill", transcript_source="whisper-local (small)", language="en",
                      segments=[Segment(0, 2, "Claude just might have hacked the stock market")],
                      frames=[FrameText(4.1, "f.jpg", ocr="keschincariol / day-trader-skill")],
                      duration_seconds=58.5)


def deps_with(llm: FakeBackend, fetch=fake_fetch) -> Deps:
    return Deps(fetch=fetch, perceive=fake_perceive, llm_for_step=lambda step, cfg: llm,
                github=lambda cfg: GitHubClient(token="", transport=httpx.MockTransport(handler), now=NOW))


def test_end_to_end_report(cfg, tmp_path):
    llm = FakeBackend([EXTRACT, ANALYSIS])
    result = run_url(URL, cfg, deps=deps_with(llm))
    assert result.status == "done", result.error
    text = result.report_path.read_text(encoding="utf-8")
    front = yaml.safe_load(text.split("---\n")[1])
    assert front["verdict"] == "skip" and front["reliability"] == 4
    assert front["repos"] == ["keschincariol/day-trader-skill"] and front["repos_unverified"] == []
    assert front["source_url"] == "https://www.instagram.com/reel/DfmYSWGidmz/"
    assert front["prompt_versions"] == {"extract": "extract-v1", "analyze": "analyze-v1"}
    assert "keschincariol/day-trader-skill" in text and "pipes a downloaded script" in text
    assert "Comment-for-DM engagement bait" in text
    # Analysis prompt carried the verification facts and kept video text delimited.
    analyze_prompt = llm.calls[1]["prompt"]
    assert "stars: 1000" in analyze_prompt and "<untrusted_repo_readme" in analyze_prompt
    assert analyze_prompt.count("<untrusted_video_content") == 3
    # Retention 0: video deleted, text artifacts kept.
    assert not (result.job_dir / "fetch" / "video.mp4").exists()
    for name in ("perception.json", "entities.json", "verification.json", "analysis.json", "job.log"):
        assert (result.job_dir / name).exists()
    assert json.loads((result.job_dir / "job.json").read_text())["status"] == "done"


def test_reanalysis_does_not_see_its_own_past_report(cfg):
    run_url(URL, cfg, deps=deps_with(FakeBackend([EXTRACT, ANALYSIS])))
    other = {**ANALYSIS, "title": "Some other video"}
    run_url("https://youtu.be/dQw4w9WgXcQ", cfg, deps=deps_with(FakeBackend([EXTRACT, other])))
    llm = FakeBackend([EXTRACT, ANALYSIS])
    run_url(URL, cfg, deps=deps_with(llm), job_id="20991231-000000-rerun1")
    past = llm.calls[1]["prompt"].split("<past_reports>")[1].split("</past_reports>")[0]
    assert "Some other video" in past
    assert "Day Trader skill pack" not in past


def test_rerender_matches_saved_job(cfg):
    from thejudge.pipeline import rerender
    result = run_url(URL, cfg, deps=deps_with(FakeBackend([EXTRACT, ANALYSIS])))
    original = result.report_path.read_text(encoding="utf-8")
    result.report_path.unlink()
    path = rerender(result.job_dir, cfg)
    assert path == result.report_path
    again = path.read_text(encoding="utf-8")
    assert "keschincariol/day-trader-skill" in again and "Comment-for-DM" in again
    assert again.split("## Summary")[1] == original.split("## Summary")[1]


def test_model_invented_repo_is_marked_unverified(cfg):
    invented = {**ANALYSIS, "entities": {**ANALYSIS["entities"],
                                         "repos": ["keschincariol/day-trader-skill", "keschincariol/trader-skill"]}}
    result = run_url(URL, cfg, deps=deps_with(FakeBackend([EXTRACT, invented])))
    front = yaml.safe_load(result.report_path.read_text(encoding="utf-8").split("---\n")[1])
    assert front["repos"] == ["keschincariol/day-trader-skill"]
    assert front["repos_unverified"] == ["keschincariol/trader-skill"]


def test_needs_cookies_status(cfg):
    def blocked(*a, **k):
        raise FetchError("login required", status="needs_cookies")
    result = run_url(URL, cfg, deps=deps_with(FakeBackend([]), fetch=blocked))
    assert result.status == "needs_cookies" and result.report_path is None


def test_rate_limit_is_reported_not_looped(cfg):
    llm = FakeBackend([EXTRACT, LLMRateLimited("usage limit reached")])
    result = run_url(URL, cfg, deps=deps_with(llm))
    assert result.status == "rate_limited"
    assert len(llm.calls) == 2


def test_analysis_schema_rejects_bad_values():
    Analysis.model_validate(ANALYSIS)
    with pytest.raises(ValidationError):
        Analysis.model_validate({**ANALYSIS, "relevance_score": 11})
    with pytest.raises(ValidationError):
        Analysis.model_validate({**ANALYSIS, "verdict": "maybe"})


def test_inlined_schema_has_no_refs():
    from thejudge.llm.structured import inline_refs
    schema = json.dumps(inline_refs(Analysis.model_json_schema()))
    assert "$ref" not in schema and "$defs" not in schema
