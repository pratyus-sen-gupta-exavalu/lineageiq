"""Column profiles and sample-data comparison.

A profile never holds raw values for text columns: it keeps counts, a value pattern, and a
bottom-k sketch of hashed values. Min and max are kept only for numeric and date columns.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

import pandas as pd

SKETCH_K = 128
MIN_ROWS = 20  # fewer non-null sample values than this gives no usable data evidence


def _norm(v) -> str:
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return str(v).strip().lower()


def _hash(v) -> int:
    return int.from_bytes(hashlib.md5(_norm(v).encode()).digest()[:8], "big")


def pattern_of(v) -> str:
    out = []
    for ch in str(v):
        c = "A" if ch.isupper() else "a" if ch.islower() else "9" if ch.isdigit() else ch
        if not out or out[-1] != c:
            out.append(c)
    return "".join(out)


def profile_values(values: pd.Series) -> dict | None:
    """Profile one sampled column. Returns None for an empty sample."""
    n = len(values)
    if n == 0:
        return None
    nonnull = values.dropna()
    nonnull = nonnull[nonnull.astype(str).str.strip() != ""]
    prof = {
        "row_count": float(n), "null_rate": round(1 - len(nonnull) / n, 4),
        "distinct_count": 0.0, "min_value": None, "max_value": None, "pattern": None, "sketch": "[]",
    }
    if nonnull.empty:
        return prof
    hashes = sorted({_hash(v) for v in nonnull})
    prof["distinct_count"] = float(len(hashes))
    prof["sketch"] = json.dumps(hashes[:SKETCH_K])
    prof["pattern"] = Counter(pattern_of(v) for v in nonnull.head(200)).most_common(1)[0][0]
    if pd.api.types.is_numeric_dtype(nonnull) and not pd.api.types.is_bool_dtype(nonnull):
        prof["min_value"], prof["max_value"] = str(float(nonnull.min())), str(float(nonnull.max()))
    elif pd.api.types.is_datetime64_any_dtype(nonnull) or all(re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", str(v)) for v in nonnull.head(20)):
        prof["min_value"], prof["max_value"] = str(nonnull.min())[:10], str(nonnull.max())[:10]
    return prof


def _sketch(p: dict) -> list[int]:
    s = p.get("sketch")
    return json.loads(s) if isinstance(s, str) else []


def _overlap(a: dict, b: dict) -> float:
    sa, sb = set(_sketch(a)), set(_sketch(b))
    if not sa or not sb:
        return 0.0
    if len(sa) < SKETCH_K and len(sb) < SKETCH_K:  # both sketches hold every distinct value
        return len(sa & sb) / min(len(sa), len(sb))
    smallest = sorted(sa | sb)[:SKETCH_K]
    return sum(1 for h in smallest if h in sa and h in sb) / len(smallest)


def _range_overlap(a: dict, b: dict) -> float | None:
    if any(pd.isna(x.get(k)) for x in (a, b) for k in ("min_value", "max_value")):
        return None
    try:
        a0, a1, b0, b1 = (float(a["min_value"]), float(a["max_value"]), float(b["min_value"]), float(b["max_value"]))
    except (TypeError, ValueError):
        pass
    else:
        lo, hi = max(a0, b0), min(a1, b1)
        union = max(a1, b1) - min(a0, b0)
        return 1.0 if union == 0 and lo == hi else max(0.0, (hi - lo) / union) if union > 0 else 0.0
    if a.get("min_value") and b.get("min_value") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(a["min_value"])):
        da, db = pd.Timestamp(a["min_value"]), pd.Timestamp(b["min_value"])
        ea, eb = pd.Timestamp(a["max_value"]), pd.Timestamp(b["max_value"])
        lo, hi = max(da, db), min(ea, eb)
        union = (max(ea, eb) - min(da, db)).days
        return 1.0 if union == 0 else max(0.0, (hi - lo).days / union)
    return None


def compare_profiles(a: dict | None, b: dict | None) -> tuple[float, dict] | None:
    """Return (score 0..1, metrics) or None when either side lacks enough data."""
    if not a or not b:
        return None
    na, nb = a["row_count"] * (1 - a["null_rate"]), b["row_count"] * (1 - b["null_rate"])
    if na < MIN_ROWS or nb < MIN_ROWS:
        return None
    overlap = _overlap(a, b)
    da, db = a["distinct_count"], b["distinct_count"]
    sim = min(da, db) / max(da, db) if max(da, db) else 0.0
    pat = 1.0 if a["pattern"] == b["pattern"] else 0.0
    rng = _range_overlap(a, b)
    rng_used = pat if rng is None else rng
    score = 0.5 * overlap + 0.2 * sim + 0.15 * pat + 0.15 * rng_used
    return round(score, 3), {
        "value_overlap": round(overlap, 3), "distinct_similarity": round(sim, 3),
        "pattern_match": pat, "range_overlap": round(rng_used, 3), "data_score": round(score, 3),
    }
