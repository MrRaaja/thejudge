"""Clusters of related reports, computed on the fly (cheap: one pass over the latest reports).

Two reports are linked when they share at least two strong terms (entities and tags, minus generic
ones), or one strong term plus similar titles. Linked reports form clusters (connected components);
the label is the terms most of the cluster shares.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from thejudge.recommend import STOP_TERMS, norm

TITLE_STOP = {"with", "your", "this", "that", "from", "into", "using", "video", "repeat", "claude", "skill",
              "skills", "code", "tool", "tools", "pack", "free", "best", "make", "just", "what", "how"}


@dataclass
class Cluster:
    label: str
    terms: list[str]
    reports: list[dict] = field(default_factory=list)  # {report_id, job_id, title, verdict}


def strong_terms(row: dict) -> set[str]:
    terms = {norm(t) for t in row.get("tags", [])}
    terms |= {norm(v.split("/")[-1]) for k, v in row.get("entities", []) if k in ("skill", "tool", "mcp", "repo")}
    return terms - STOP_TERMS


def title_words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{4,}", (title or "").lower()) if w not in TITLE_STOP}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def find_clusters(rows: list[dict], min_size: int = 2) -> list[Cluster]:
    n = len(rows)
    strong = [strong_terms(r) for r in rows]
    words = [title_words(r.get("title", "")) for r in rows]
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            shared = strong[i] & strong[j]
            if len(shared) >= 2 or (shared and jaccard(words[i], words[j]) >= 0.3):
                parent[find(i)] = find(j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in groups.values():
        if len(members) < min_size:
            continue
        counts = Counter(t for i in members for t in strong[i])
        common = [t for t, c in counts.most_common() if c >= 2][:4]
        out.append(Cluster(label=", ".join(common[:3]) or "related", terms=common,
                           reports=[{k: rows[i].get(k) for k in ("report_id", "job_id", "title", "verdict")}
                                    for i in members]))
    return sorted(out, key=lambda c: -len(c.reports))


def cluster_of(clusters: list[Cluster], job_id: int) -> Cluster | None:
    return next((c for c in clusters if any(r["job_id"] == job_id for r in c.reports)), None)
