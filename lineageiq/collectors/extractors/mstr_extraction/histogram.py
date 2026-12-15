"""
MicroStrategy's histogram binning, reconstructed. A histogram visualization's
grid holds one metric value per attribute element (e.g. Claimamount per
Claimid) and MicroStrategy bins those values client-side. Its style record's
props carry the bins it last drew (xBinsStart / xBinsSize / xBinsEnd --
seen on "Policy & Claim Detail Dashboard - CS"), which
tableau_dossier_migrator._histogram_bins prefers; this inference is the
fallback for a record without them.

The rule below reproduces its bins exactly on that dashboard (624 claims,
738 .. 2,302,198.8 -> 10 bins of 250,000 from 500: 400/102/60/23/18/11/5/2/2/1):

  * bin count  = Sturges: ceil(log2(n)) + 1 over the n element values;
  * bin width  = (max - min) / bin count, rounded UP to 1, 2, 2.5 or 5 x 10^k;
  * bin start  = min rounded DOWN the same way, but never more than one bin
    below min (so a narrow range far from zero doesn't start at a round
    number many empty bins away).

It is an inference from observed output, so its metadata is tagged
"origin": "inferred".
"""
import math

_NICE_STEPS = (1.0, 2.0, 2.5, 5.0, 10.0)


def _nice_ceil(x: float) -> float:
    """The smallest 1/2/2.5/5 x 10^k at or above x (x > 0)."""
    p = 10 ** math.floor(math.log10(x))
    return next(step * p for step in _NICE_STEPS if x / p <= step + 1e-9)


def _nice_floor(x: float) -> float:
    """The largest 1/2/2.5/5 x 10^k at or below x (x > 0)."""
    p = 10 ** math.floor(math.log10(x))
    return next(step * p for step in reversed(_NICE_STEPS[:-1]) if x / p >= step - 1e-9)


def infer_histogram_bins(values: list) -> dict | None:
    """{"bin_start", "bin_width", "bin_count", "element_count", "min", "max"}, or None with no numeric values."""
    nums = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)]
    if not nums:
        return None
    lo, hi, n = min(nums), max(nums), len(nums)
    raw = (hi - lo) / (math.ceil(math.log2(n)) + 1) if n > 1 else 0.0
    width = _nice_ceil(raw) if raw > 0 else 1.0
    aligned = math.floor(lo / width) * width
    start = max(_nice_floor(lo), aligned) if lo > 0 else aligned
    count = max(1, math.ceil((hi - start) / width))
    return {"bin_start": start, "bin_width": width, "bin_count": count, "element_count": n, "min": lo, "max": hi}


def histogram_counts(values: list, bins: dict) -> list[int]:
    """Elements per bin under `bins` (the maximum falls in the last bin, as MicroStrategy draws it)."""
    counts = [0] * bins["bin_count"]
    for v in values:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            k = math.floor((v - bins["bin_start"]) / bins["bin_width"])
            counts[min(max(k, 0), bins["bin_count"] - 1)] += 1
    return counts


def histogram_chart_config(attributes: list[dict], metrics: list[dict], raw_rows: list) -> dict | None:
    """
    A histogram visualization's chart_config: which attribute is counted,
    which metric is binned, and the bins MicroStrategy draws for the values
    the visualization returned at extraction time.
    """
    if not attributes or not metrics:
        return None
    # One metric: every raw cell is its value, whichever axis the attribute
    # is on (a crosstab returns one row of N values, otherwise N rows of 1).
    values = [v for row in raw_rows or [] for v in (row if isinstance(row, list) else [row])] if len(metrics) == 1 else []
    bins = infer_histogram_bins(values)
    attr, metric = attributes[0], metrics[0]
    return {
        "kind": "histogram",
        "count_attribute_id": attr.get("id"), "count_attribute_name": attr.get("name"),
        "value_metric_id": metric.get("id"), "value_metric_name": metric.get("name"),
        "bin_rule": "sturges_nice",
        **(bins or {}),
        "origin": "inferred",
    }
