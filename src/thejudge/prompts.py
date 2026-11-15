"""Versioned prompt files in prompts/<name>.md.

Format:
    ---
    version: analyze-v1
    ---
    ## system
    ...
    ## user
    ... {{placeholder}} ...

Placeholders use {{name}} so JSON braces in prompts need no escaping.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from thejudge.config import REPO_ROOT

PROMPTS_DIR = REPO_ROOT / "prompts"


@dataclass
class Prompt:
    name: str
    version: str
    system: str
    user_template: str

    def render(self, **values: str) -> str:
        def sub(m: re.Match) -> str:
            key = m.group(1)
            if key not in values:
                raise KeyError(f"prompt {self.name} needs {{{{{key}}}}}")
            return values[key]

        return re.sub(r"\{\{(\w+)\}\}", sub, self.user_template)


def load_prompt(name: str, directory: Path | None = None) -> Prompt:
    text = ((directory or PROMPTS_DIR) / f"{name}.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    if not m:
        raise ValueError(f"prompts/{name}.md has no frontmatter")
    meta = yaml.safe_load(m.group(1)) or {}
    body = m.group(2)
    parts = re.split(r"^## (system|user)\s*$", body, flags=re.MULTILINE)
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if "system" not in sections or "user" not in sections:
        raise ValueError(f"prompts/{name}.md needs '## system' and '## user' sections")
    return Prompt(name=name, version=str(meta["version"]), system=sections["system"],
                  user_template=sections["user"])


def wrap_untrusted(kind: str, text: str) -> str:
    """Delimit untrusted text. Neutralize any attempt to close the delimiter early."""
    safe = re.sub(r"</?\s*untrusted", "[tag removed]", text or "", flags=re.IGNORECASE)
    return f'<untrusted_video_content kind="{kind}">\n{safe.strip() or "(none)"}\n</untrusted_video_content>'


def wrap_untrusted_repo(slug: str, text: str) -> str:
    safe = re.sub(r"</?\s*untrusted", "[tag removed]", text or "", flags=re.IGNORECASE)
    return f'<untrusted_repo_readme repo="{slug}">\n{safe.strip() or "(none)"}\n</untrusted_repo_readme>'


def read_config_text(path: Path) -> str:
    """Read config/profile.md or my_stack.md; fall back to the shipped *.example.md next to it."""
    for p in (path, path.with_name(f"{path.stem}.example{path.suffix}")):
        if p.exists():
            return p.read_text(encoding="utf-8")
    return "(not provided)"
