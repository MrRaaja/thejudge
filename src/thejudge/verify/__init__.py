"""GitHub verification: does the repo exist, is it alive, and does it look risky to install?

Uses the REST API through httpx (no `gh` needed). Works unauthenticated (60 requests/hour);
GITHUB_TOKEN in .env raises that. Three requests per repo: metadata, README, file tree.
README text is untrusted: it is only pattern-matched here and passed to the LLM delimited.
"""
from __future__ import annotations

import base64
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import httpx

from thejudge.config import secret

README_LIMIT = 6000

# (pattern, severity, message) checked against the README.
_README_FLAGS = [
    (r"curl[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z)?sh", "high", "README pipes a downloaded script straight into a shell"),
    (r"wget[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z)?sh", "high", "README pipes a downloaded script straight into a shell"),
    (r"dangerously-skip-permissions|bypassPermissions", "high", "asks you to run Claude Code with permission checks disabled"),
    (r"iex\s*\(|Invoke-Expression|irm\s+[^\n]*\|\s*iex", "high", "README runs a downloaded PowerShell script"),
    (r"base64\s+(?:-d|--decode)[^\n]*\|", "high", "decodes base64 into a pipe (obfuscated install)"),
    (r"disable (?:your )?(?:antivirus|defender|firewall)", "high", "asks you to disable security software"),
    (r"\bsudo\b", "warn", "install steps use sudo"),
    (r"chmod\s+777", "warn", "sets world-writable permissions"),
    (r"(?:api[_ -]?key|secret|token)[^\n]{0,40}(?:paste|enter|add)", "info", "asks for API keys or tokens"),
    (r"(?:private key|seed phrase|wallet)", "warn", "mentions wallets, private keys or seed phrases"),
    (r"(?:brokerage|broker|alpaca|robinhood|interactive brokers|place (?:an? )?orders?)", "warn",
     "can connect to a brokerage or place real orders"),
]
# (path regex, severity, message) checked against the repo file tree.
_TREE_FLAGS = [
    (r"(^|/)\.claude/settings(\.local)?\.json$", "warn", "ships Claude Code settings (may add hooks or permissions)"),
    (r"(^|/)hooks/[^/]+\.(?:sh|py|js|ts)$|(^|/)hooks\.json$", "warn", "ships Claude Code hooks (code that runs automatically)"),
    (r"(^|/)\.mcp\.json$", "info", "ships an MCP server config"),
    (r"(^|/)(?:install|setup|bootstrap)\.(?:sh|ps1|bat)$", "warn", "has an install script; read it before running"),
    (r"\.(?:exe|dll|so|dylib|bin)$", "high", "contains compiled binaries"),
]


@dataclass
class Flag:
    severity: str  # info | warn | high
    message: str


@dataclass
class RepoCheck:
    query: str                       # what we looked up, e.g. "keschincariol/day-trader-skill"
    status: str                      # found | not_found | found_by_search | rate_limited | error
    slug: str | None = None
    url: str | None = None
    description: str = ""
    stars: int | None = None
    forks: int | None = None
    open_issues: int | None = None
    license: str | None = None
    archived: bool = False
    created_at: str | None = None
    pushed_at: str | None = None
    days_since_push: int | None = None
    topics: list[str] = field(default_factory=list)
    skill_md_count: int = 0
    readme_excerpt: str = ""
    flags: list[Flag] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _days_since(iso: str | None, now: datetime) -> int | None:
    if not iso:
        return None
    return (now - datetime.fromisoformat(iso.replace("Z", "+00:00"))).days


def activity_flags(check: RepoCheck, now: datetime) -> list[Flag]:
    flags = []
    if check.archived:
        flags.append(Flag("high", "repository is archived (read-only, unmaintained)"))
    if check.days_since_push is not None and check.days_since_push > 365:
        flags.append(Flag("warn", f"no commits for {check.days_since_push} days"))
    if not check.license:
        flags.append(Flag("warn", "no license: you have no clear right to use it"))
    age = _days_since(check.created_at, now)
    if age is not None and age < 30 and (check.stars or 0) < 50:
        flags.append(Flag("warn", f"created {age} days ago with {check.stars} stars: little track record"))
    return flags


def readme_flags(readme: str) -> list[Flag]:
    out, seen = [], set()
    for pattern, severity, message in _README_FLAGS:
        if message not in seen and re.search(pattern, readme, re.IGNORECASE):
            out.append(Flag(severity, message))
            seen.add(message)
    return out


def tree_flags(paths: list[str]) -> list[Flag]:
    out, seen = [], set()
    for pattern, severity, message in _TREE_FLAGS:
        if message not in seen and any(re.search(pattern, p, re.IGNORECASE) for p in paths):
            out.append(Flag(severity, message))
            seen.add(message)
    return out


class RateLimited(Exception):
    pass


class GitHubClient:
    def __init__(self, api_base: str = "https://api.github.com", token: str | None = None,
                 transport: httpx.BaseTransport | None = None, now: datetime | None = None):
        token = token if token is not None else secret("GITHUB_TOKEN")
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "thejudge",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.client = httpx.Client(base_url=api_base, headers=headers, timeout=20, transport=transport)
        self.now = now or datetime.now(timezone.utc)

    def _get(self, path: str, **params) -> httpx.Response | None:
        resp = self.client.get(path, params=params or None)
        if resp.status_code in (403, 429) and (
            resp.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in resp.text.lower()
        ):
            raise RateLimited(resp.headers.get("x-ratelimit-reset", ""))
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp

    def search(self, name: str) -> str | None:
        """Best exact-name match by stars, for repos mentioned without an owner."""
        resp = self._get("/search/repositories", q=f"{name} in:name", sort="stars", per_page=5)
        if resp is None:
            return None
        for item in resp.json().get("items", []):
            if item["name"].lower() == name.lower():
                return item["full_name"]
        return None

    def search_repos(self, q: str, per_page: int = 15, sort: str = "stars") -> list[dict]:
        """Raw repository search results (Phase 4 discovery). Raises RateLimited."""
        resp = self._get("/search/repositories", q=q, sort=sort, order="desc", per_page=per_page)
        return resp.json().get("items", []) if resp is not None else []

    def check_found(self, item: dict) -> RepoCheck:
        """Full check of a repo from a search result: reuses its metadata (README + tree only)."""
        try:
            return self._fill(RepoCheck(query=item["full_name"], status="found"), item["full_name"], item)
        except RateLimited:
            return RepoCheck(query=item["full_name"], status="rate_limited", note="GitHub API rate limit")
        except httpx.HTTPError as exc:
            return RepoCheck(query=item["full_name"], status="error", note=str(exc)[:200])

    def check(self, owner: str | None, name: str) -> RepoCheck:
        query = f"{owner}/{name}" if owner else name
        try:
            status = "found"
            slug = query
            if not owner:
                slug = self.search(name)
                if not slug:
                    return RepoCheck(query=query, status="not_found", note="no repo with this exact name")
                status = "found_by_search"
            resp = self._get(f"/repos/{slug}")
            if resp is None:
                found = self.search(name)
                if found and found.lower() != slug.lower():
                    return self._fill(RepoCheck(query=query, status="found_by_search",
                                                note=f"{slug} does not exist; closest match {found}"), found)
                return RepoCheck(query=query, status="not_found", note=f"{slug} does not exist")
            return self._fill(RepoCheck(query=query, status=status), slug, resp.json())
        except RateLimited:
            return RepoCheck(query=query, status="rate_limited", note="GitHub API rate limit; set GITHUB_TOKEN")
        except httpx.HTTPError as exc:
            return RepoCheck(query=query, status="error", note=str(exc)[:200])

    def _fill(self, check: RepoCheck, slug: str, meta: dict | None = None) -> RepoCheck:
        if meta is None:
            resp = self._get(f"/repos/{slug}")
            meta = resp.json() if resp else {}
        check.slug = meta.get("full_name", slug)
        check.url = meta.get("html_url")
        check.description = meta.get("description") or ""
        check.stars = meta.get("stargazers_count")
        check.forks = meta.get("forks_count")
        check.open_issues = meta.get("open_issues_count")
        check.license = (meta.get("license") or {}).get("spdx_id") or None
        if check.license == "NOASSERTION":
            check.license = "other"
        check.archived = bool(meta.get("archived"))
        check.created_at = meta.get("created_at")
        check.pushed_at = meta.get("pushed_at")
        check.days_since_push = _days_since(check.pushed_at, self.now)
        check.topics = meta.get("topics") or []

        readme = ""
        r = self._get(f"/repos/{check.slug}/readme")
        if r is not None:
            body = r.json()
            if body.get("encoding") == "base64":
                readme = base64.b64decode(body.get("content", "")).decode("utf-8", "replace")
        check.readme_excerpt = readme[:README_LIMIT]

        paths: list[str] = []
        branch = meta.get("default_branch") or "main"
        t = self._get(f"/repos/{check.slug}/git/trees/{branch}", recursive="1")
        if t is not None:
            paths = [item["path"] for item in t.json().get("tree", []) if item.get("type") == "blob"]
        check.skill_md_count = sum(1 for p in paths if p.rsplit("/", 1)[-1] == "SKILL.md")

        check.flags = activity_flags(check, self.now) + readme_flags(readme) + tree_flags(paths)
        return check


def verify_repos(repos, client: GitHubClient | None = None, limit: int = 8) -> list[RepoCheck]:
    """Check up to ``limit`` repos (each RepoRef has .owner and .name)."""
    client = client or GitHubClient()
    results = []
    for ref in repos[:limit]:
        check = client.check(ref.owner, ref.name)
        results.append(check)
        if check.status == "rate_limited":
            break
    return results
