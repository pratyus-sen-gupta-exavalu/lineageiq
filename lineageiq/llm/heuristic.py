"""Offline stand-in for an LLM, used in demo mode and tests. No network, no cost."""

from __future__ import annotations

import json
import re

from ..stitch.names import canon_tokens

# words treated as the same business concept
SYNONYMS = [
    {"client", "customer", "cust"},
    {"type", "category", "class", "segment", "kind"},
    {"amount", "amt", "value", "total"},
]


def _concept(tokens: list[str]) -> frozenset:
    out = []
    for t in tokens:
        for i, grp in enumerate(SYNONYMS):
            if t in grp:
                t = f"#{i}"
                break
        out.append(t)
    return frozenset(out)


class HeuristicLLM:
    name = "heuristic (offline demo)"

    def complete_json(self, system: str, user: str) -> dict:
        m = re.search(r"SOURCE_COLUMNS:\s*(\[.*?\])\s*TARGET_COLUMNS:\s*(\[.*?\])", user, re.S)
        if not m:
            return {"matches": []}
        src, tgt = json.loads(m.group(1)), json.loads(m.group(2))
        matches = []
        for s in src:
            cs = _concept(canon_tokens(s["name"]))
            for t in tgt:
                if _concept(canon_tokens(t["name"])) == cs:
                    matches.append({
                        "source": s["name"], "target": t["name"], "confidence": 0.86,
                        "reason": "Names describe the same business concept (offline heuristic)",
                    })
        return {"matches": matches}
