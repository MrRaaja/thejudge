"""Entity extraction: GitHub repos, skills, MCP servers, tools, commands, prompts.

Two layers, merged:
- regex for the unambiguous cases (github.com links, install commands with owner/repo);
- one LLM pass (step "extract") for the rest, e.g. a repo shown on screen as
  "keschincariol / day-trader-skill" in GitHub's UI, or a skill named only in speech.
"""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from thejudge.llm.base import LLMBackend
from thejudge.llm.structured import call_validated
from thejudge.prompts import load_prompt, wrap_untrusted

_GH_URL = re.compile(r"github\.com/([A-Za-z0-9][\w-]{0,38})/([\w.-]{1,100})", re.IGNORECASE)
_SLUG = r"([A-Za-z0-9][\w-]{0,38})/([\w.-]{1,100})"
_INSTALL_SLUG = re.compile(
    r"(?:skills add|plugin marketplace add|plugin install|marketplace add|git clone|degit|"
    r"gh repo clone|uvx --from git\+https://github\.com/)\s+(?:https://github\.com/)?" + _SLUG,
    re.IGNORECASE,
)
_COMMAND = re.compile(
    r"((?:npx|npm (?:i|install)|pnpm (?:add|dlx)|pip install|uv (?:add|tool install)|uvx|pipx install|"
    r"brew install|claude (?:mcp add|plugin)|/plugin|git clone|docker run|curl|wget)\s[^\n]{2,160})",
    re.IGNORECASE,
)
_NOT_REPOS = {"issues", "pulls", "blob", "tree", "releases", "wiki", "actions", "settings", "orgs", "topics"}


class RepoRef(BaseModel):
    owner: str | None = Field(None, description="GitHub owner/org if known, else null")
    name: str = Field(description="Repository name")
    evidence: str = Field("", description="Where it appeared, e.g. 'on screen at 00:04'")

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}" if self.owner else self.name


class Extracted(BaseModel):
    repos: list[RepoRef] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list, description="Claude skill names")
    mcp_servers: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list, description="Apps, CLIs, libraries, services")
    commands: list[str] = Field(default_factory=list, description="Shell or slash commands, verbatim")
    prompts: list[str] = Field(default_factory=list, description="Prompt text shown or read out, verbatim")
    links: list[str] = Field(default_factory=list, description="Non-GitHub URLs or domains")


def _clean_name(name: str) -> str:
    return re.sub(r"\.git$", "", name.rstrip(".,;:)"))


def regex_extract(text: str) -> Extracted:
    repos: dict[str, RepoRef] = {}
    for rx in (_GH_URL, _INSTALL_SLUG):
        for m in rx.finditer(text):
            owner, name = m.group(1), _clean_name(m.group(2))
            if owner.lower() in _NOT_REPOS or not name or name.lower() in _NOT_REPOS:
                continue
            repos.setdefault(f"{owner}/{name}".lower(), RepoRef(owner=owner, name=name, evidence="regex"))
    commands = list(dict.fromkeys(m.group(1).strip() for m in _COMMAND.finditer(text)))
    return Extracted(repos=list(repos.values()), commands=commands)


def merge(a: Extracted, b: Extracted) -> Extracted:
    repos: dict[str, RepoRef] = {}
    for r in a.repos + b.repos:
        key = r.name.lower()
        have = repos.get(key)
        # A ref with a known owner replaces one without.
        if have is None or (have.owner is None and r.owner):
            repos[key] = r
        elif r.owner and have.owner and r.owner.lower() != have.owner.lower():
            repos[f"{r.owner}/{r.name}".lower()] = r

    def union(x: list[str], y: list[str]) -> list[str]:
        seen: dict[str, str] = {}
        for item in x + y:
            if item.strip():
                seen.setdefault(item.strip().lower(), item.strip())
        return list(seen.values())

    return Extracted(
        repos=list(repos.values()),
        skills=union(a.skills, b.skills),
        mcp_servers=union(a.mcp_servers, b.mcp_servers),
        tools=union(a.tools, b.tools),
        commands=union(a.commands, b.commands),
        prompts=union(a.prompts, b.prompts),
        links=union(a.links, b.links),
    )


def extract_entities(
    backend: LLMBackend | None, *, caption: str, transcript: str, ocr: str, workdir: Path
) -> tuple[Extracted, str]:
    """Return merged entities and the prompt version used ("regex-only" without a backend)."""
    regex = regex_extract("\n".join((caption, transcript, ocr)))
    if backend is None:
        return regex, "regex-only"
    prompt = load_prompt("extract")
    user = prompt.render(
        caption=wrap_untrusted("caption", caption),
        transcript=wrap_untrusted("transcript", transcript),
        ocr=wrap_untrusted("on_screen_text", ocr),
    )
    llm, _ = call_validated(backend, Extracted, system=prompt.system, prompt=user, workdir=workdir)
    return merge(regex, llm), prompt.version
