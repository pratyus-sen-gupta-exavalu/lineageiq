"""Column-name normalisation and rule-based scoring."""

from __future__ import annotations

import difflib
import re

ABBREV = {
    "cust": "customer", "amt": "amount", "qty": "quantity", "num": "number", "nbr": "number",
    "dt": "date", "desc": "description", "addr": "address", "no": "number", "cd": "code",
}

FAMILIES = {
    "number": ("number", "int", "bigint", "smallint", "tinyint", "decimal", "numeric", "double", "float", "long", "integer"),
    "string": ("varchar", "char", "string", "clob", "text", "nvarchar", "nchar"),
    "date": ("date", "timestamp", "datetime"),
    "bool": ("bool", "boolean", "bit"),
}


def canon_tokens(name: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    toks = [t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t]
    return [ABBREV.get(t, t) for t in toks]


def canon(name: str) -> str:
    return " ".join(canon_tokens(name))


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def family(dtype: str | None) -> str:
    d = (dtype or "").lower()
    for fam, keys in FAMILIES.items():
        if any(d.startswith(k) for k in keys):
            return fam
    return "other"


def rule_score(a: str, b: str, ta: str | None = None, tb: str | None = None) -> tuple[float, str] | None:
    """Score two column names; None means no rule match."""
    if a.lower() == b.lower():
        score, why = 1.0, "Identical name"
    elif norm(a) == norm(b):
        score, why = 0.98, "Same name apart from case and separators"
    elif canon(a) == canon(b):
        score, why = 0.95, "Same name after expanding abbreviations"
    else:
        r = difflib.SequenceMatcher(None, canon(a), canon(b)).ratio()
        if r < 0.85:
            return None
        score, why = round(0.9 * r, 2), f"Similar names (similarity {r:.2f})"
    fa, fb = family(ta), family(tb)
    if fa != "other" and fb != "other" and fa != fb:
        return round(score * 0.6, 2), why + "; data types differ"
    return score, why
