"""The analysis result: what the LLM must return, validated with pydantic."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Score = Field(ge=1, le=10)


class Claim(BaseModel):
    claim: str = Field(description="One concrete claim the video makes")
    status: Literal["verified", "unverified", "false", "outdated"]
    reason: str = Field(description="Why, citing the verification facts when they apply")


class Entities(BaseModel):
    repos: list[str] = Field(default_factory=list, description="owner/name")
    skills: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    mcps: list[str] = Field(default_factory=list)


class Analysis(BaseModel):
    title: str = Field(description="Short descriptive title, not the video's clickbait")
    one_line_summary: str
    summary: list[str] = Field(description="3-7 bullets of what the video says and shows")
    claims: list[Claim]
    reliability_score: int = Score
    reliability_reason: str
    hype_flags: list[str] = Field(description="Hype or manipulation patterns; empty if none")
    relevance_score: int = Score
    relevance_reason: str = Field(description="Relative to the user's profile")
    usefulness_score: int = Score
    usefulness_reason: str
    novelty: Literal["new", "variant", "already_have"]
    novelty_reason: str
    related_reports: list[str] = Field(default_factory=list, description="Titles of similar past reports")
    effort_to_apply: Literal["low", "medium", "high"]
    apply_steps: list[str] = Field(description="Concrete steps for the user's setup; empty if verdict is skip")
    security_notes: list[str] = Field(description="One or more notes per repo/skill/MCP/command mentioned")
    entities: Entities
    tags: list[str] = Field(description="3-8 lowercase tags")
    verdict: Literal["apply_now", "try_later", "reference_only", "skip"]
