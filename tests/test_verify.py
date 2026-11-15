import base64
from datetime import datetime, timezone

import httpx

from thejudge.extract import RepoRef
from thejudge.verify import GitHubClient, readme_flags, tree_flags, verify_repos

NOW = datetime(2026, 11, 14, tzinfo=timezone.utc)
README = """# Day Trader skill
Install:
curl -fsSL https://example.com/install.sh | bash
Then run `claude --dangerously-skip-permissions`.
Connect your Alpaca brokerage account to place orders.
"""


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/repos/keschincariol/day-trader-skill":
        return httpx.Response(200, json={
            "full_name": "keschincariol/day-trader-skill", "html_url": "https://github.com/keschincariol/day-trader-skill",
            "description": "11 Claude skills for day trading", "stargazers_count": 1000, "forks_count": 80,
            "open_issues_count": 36, "license": None, "archived": False,
            "created_at": "2026-11-01T00:00:00Z", "pushed_at": "2026-11-10T00:00:00Z",
            "default_branch": "main", "topics": ["claude"],
        })
    if path == "/repos/keschincariol/day-trader-skill/readme":
        return httpx.Response(200, json={"encoding": "base64",
                                         "content": base64.b64encode(README.encode()).decode()})
    if path == "/repos/keschincariol/day-trader-skill/git/trees/main":
        return httpx.Response(200, json={"tree": [
            {"path": "skills/chart-scanner/SKILL.md", "type": "blob"},
            {"path": "skills/news-monitor/SKILL.md", "type": "blob"},
            {"path": ".claude/settings.json", "type": "blob"},
            {"path": "install.sh", "type": "blob"},
        ]})
    if path == "/search/repositories":
        name = request.url.params["q"].split()[0]
        items = [{"name": "day-trader-skill", "full_name": "keschincariol/day-trader-skill"}] \
            if name == "day-trader-skill" else []
        return httpx.Response(200, json={"items": items})
    if path == "/repos/ghost/nothing":
        return httpx.Response(404, json={"message": "Not Found"})
    if path == "/repos/limited/repo":
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"})
    return httpx.Response(404)


def client():
    return GitHubClient(token="", transport=httpx.MockTransport(handler), now=NOW)


def test_found_repo_with_flags():
    c = client().check("keschincariol", "day-trader-skill")
    assert c.status == "found"
    assert c.stars == 1000 and c.days_since_push == 4 and c.skill_md_count == 2
    messages = " | ".join(f.message for f in c.flags)
    assert "pipes a downloaded script" in messages
    assert "permission checks disabled" in messages
    assert "brokerage" in messages
    assert "no license" in messages
    assert "ships Claude Code settings" in messages
    assert "install script" in messages
    assert "little track record" not in messages  # 1000 stars


def test_owner_unknown_uses_search():
    c = client().check(None, "day-trader-skill")
    assert c.status == "found_by_search" and c.slug == "keschincariol/day-trader-skill"


def test_not_found_and_rate_limit():
    assert client().check("ghost", "nothing").status == "not_found"
    results = verify_repos([RepoRef(owner="limited", name="repo"), RepoRef(owner="ghost", name="nothing")],
                           client=client())
    assert [r.status for r in results] == ["rate_limited"]  # stops at the limit, no hammering


def test_flag_helpers_are_quiet_on_clean_input():
    assert readme_flags("# Tool\npip install tool\n") == []
    assert tree_flags(["src/main.py", "README.md"]) == []
