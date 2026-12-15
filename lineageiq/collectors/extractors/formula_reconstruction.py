"""
Reconstructs an embedded derived metric's formula from the report's own
computed output, when MicroStrategy's REST API has no way to expose it
directly (see app.services.mstr_extractor.enrich_metric_formulas's own
"embedded derived metric" note -- confirmed exhaustively unavailable via
every REST angle this environment offers, checked on both report and
dossier object types, and against MicroStrategy's own public REST API
documentation).

Not a guess: a candidate formula (a small, fixed set of shapes over the
other already-known metric values on the same rows -- single-variable
rename/re-scale, constant-minus-x complement, and pairwise ratio,
product, sum, difference, and rate-over-own-total, each with a few common
reporting scale factors) is only accepted once it reproduces the
metric's real value on every sampled row. Live-verified against a real
report ("Regional Market Exposure & Pricing Performance Report") before
this was written: this approach independently rediscovered
"Slide Rate per $1k Exposure = Slide Premium / (Coverage A / 1000)" and
"Market Rate per $1k Exposure = Quoted Premium / (Coverage A / 1000)",
matched to within floating-point noise (~1e-11) across every one of 6
rows. A metric with no matching candidate is reported as not found, never
as a wrong guess -- the whole point is that a false "this is the formula"
is worse for a migration than an honest gap. (Genuinely unreachable this
way: a single-operand aggregate like COUNT/DISTINCTCOUNT over a raw
attribute, when that count isn't already sitting on the dataset as its
own catalog metric -- this module only ever combines already-computed
metric VALUES, it has no access to attribute-grain fact data to count
over. That case stays an honest gap, not a wrong guess.)

Runs automatically as part of plain extraction, at zero extra network
cost for its first pass: the metrics list and a row sample are both
already sitting in the same instance/visualization response
app.services.mstr_extractor fetches anyway to build the grid, so this
module never opens its own connection or issues its own request -- it's
handed that data in-process (see
app.services.mstr_extractor._reconstruct_unresolved_derived_metrics,
which additionally caps the sample it passes in so the candidate search
below stays cheap regardless of how many rows the underlying report
actually has).

A metric still unresolved after that free pass gets one more attempt --
app.services.mstr_extractor._reconstruct_via_dataset_metrics fetches
sibling metrics that exist on the same dataset but were never selected
onto this particular report/visualization (real catalog objects, unlike
the target itself), row-aligns them, and hands them in here as
extra_columns. This is a real network call, only made when the free pass
already failed. See that function's own docstring for how alignment is
verified before any candidate is trusted.
"""

# Relative tolerance for accepting a candidate -- loose enough to absorb
# ordinary floating-point/display rounding, tight enough that an
# unrelated pair of metrics essentially never passes by coincidence.
# The real formulas confirmed live this session matched to ~1e-11.
_TOLERANCE = 1e-6

_SCALES: list[tuple[float, str]] = [
    (1.0, ""),
    (1000.0, " / 1,000"),
    (100.0, " / 100"),
    (1_000_000.0, " / 1,000,000"),
]


def _values_close(target: list[float], computed: list[float | None]) -> bool:
    if len(target) != len(computed):
        return False
    for t, c in zip(target, computed):
        if c is None:
            return False
        denom = max(abs(t), 1e-9)
        if abs(t - c) / denom > _TOLERANCE:
            return False
    return True


def _safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _candidates_for_pair(a_name: str, a_vals: list[float], b_name: str, b_vals: list[float]):
    """Yields (formula_text, computed_values) for every candidate shape over this one ordered pair (a, b)."""
    for scale, suffix in _SCALES:
        divisor_vals = b_vals if scale == 1.0 else [b / scale for b in b_vals]
        # Parens are load-bearing, not cosmetic: "[A] / [B] / 1,000" reads
        # left-to-right as (A / B) / 1000 -- a completely different (and
        # wrong) value from the A / (B / 1000) actually computed and
        # verified below. Confirmed live this session that the unscaled
        # divide-by-divided-scale shape is the real formula -- the label
        # has to say so unambiguously.
        label = f"[{a_name}] / ([{b_name}]{suffix})" if suffix else f"[{a_name}] / [{b_name}]"
        yield label, [_safe_div(a, b) for a, b in zip(a_vals, divisor_vals)]
    yield f"[{a_name}] * [{b_name}]", [a * b for a, b in zip(a_vals, b_vals)]
    yield f"[{a_name}] + [{b_name}]", [a + b for a, b in zip(a_vals, b_vals)]
    yield f"[{a_name}] - [{b_name}]", [a - b for a, b in zip(a_vals, b_vals)]
    # Rate-over-its-own-total shape -- e.g. "Retention Rate = Retained /
    # (Retained + Lost)" -- one metric divided by the sum of itself and
    # another, a single-variable-pair pattern arithmetic ratios above can't
    # express (they only divide a BY b, never a BY (a + b)). Still just
    # O(pairs), not O(triples): the "total" side is built from the same two
    # operands already being tested, no third metric needed. The matching
    # loop below calls this once per ORDERED pair (a, b) and (b, a) -- since
    # "+" is commutative, both orderings would otherwise yield the same two
    # formulas back to back under differently-ordered labels, which the
    # caller can't tell apart from two genuinely different candidates and
    # would wrongly report as "ambiguous". Gating on a_name < b_name makes
    # each unordered pair contribute this shape exactly once.
    if a_name < b_name:
        total = [a + b for a, b in zip(a_vals, b_vals)]
        yield f"[{a_name}] / ([{a_name}] + [{b_name}])", [_safe_div(a, t) for a, t in zip(a_vals, total)]
        yield f"[{b_name}] / ([{a_name}] + [{b_name}])", [_safe_div(b, t) for b, t in zip(b_vals, total)]


def _single_candidates(name: str, vals: list[float]):
    """
    Yields (formula_text, computed_values) for a plain rename/re-scale of
    ONE other metric -- e.g. a derived metric that's just an existing
    catalog metric surfaced under a friendlier display name, or the same
    quantity stored at a different percentage scale (0-1 vs 0-100). Cheap
    (O(columns), no pairing) and catches cases the pairwise/complement
    shapes structurally can't: there's no second operand to combine with.
    """
    yield f"[{name}]", list(vals)
    for scale, suffix in _SCALES[1:]:
        yield f"[{name}]{suffix}", [v / scale for v in vals]
        yield f"[{name}] * {scale:g}", [v * scale for v in vals]


# Ratio/percentage pairs are often stored as each other's complement --
# e.g. "Underwriting Margin = 1 - Combined Ratio" -- a single-variable
# transform, not a combination of two OTHER metrics, so _candidates_for_pair
# above can't express it. Live-confirmed against a real dossier this
# session ("Insurance Dashboard", Underwriting Margin/Combined Ratio,
# matched exactly across all 10 sampled rows). 1 and 100 cover the two
# conventional scales such a ratio is stored at.
_COMPLEMENT_CONSTANTS: tuple[float, ...] = (1.0, 100.0)


def _complement_candidates(name: str, vals: list[float]):
    """Yields (formula_text, computed_values) for "constant minus this one other metric"."""
    for c in _COMPLEMENT_CONSTANTS:
        const_label = "1" if c == 1.0 else f"{c:g}"
        yield f"{const_label} - [{name}]", [c - v for v in vals]


def reconstruct_formulas_from_sample(
    metrics: list[dict], raw_rows: list[list], derived_metric_names: list[str],
    extra_columns: dict[str, list[float]] | None = None,
    min_rows: int = 2,
) -> list[dict]:
    """
    metrics/raw_rows: exactly parse_grid's metrics list and the row-major
    data.metricValues.raw already fetched for this report or
    visualization -- positionally aligned, per
    app.services.mstr_extractor's own instance-response handling.
    derived_metric_names: which of this report's metrics to attempt --
    callers pass exactly the ones already flagged as unresolved "embedded
    derived metric", not every metric, so one whose formula already
    resolved via the normal SQL-parsing path isn't redundantly retested
    here.
    extra_columns: additional candidate operands not selected onto this
    report/visualization's own grid at all -- e.g. a sibling metric on the
    same dataset that IS a real catalog object, fetched and row-aligned
    separately by app.services.mstr_extractor._reconstruct_via_dataset_metrics
    (this module still never opens its own connection; alignment across
    two separate instance calls is the caller's job). Must already be in
    the exact same row order as raw_rows -- verified live 2026-09-15
    against "Slide Premium per Sq Ft" on "Regional Market Exposure &
    Pricing Performance Report": the metric had no matching candidate
    among the report's own selected metrics, but resolved to exactly
    "[Slide Premium] / [Square Feet]" once "Square Feet" (a real metric on
    the same cube, just never selected onto this report) was supplied here
    -- matched to full floating-point precision across all 6 sampled rows.
    min_rows: the default of 2 requires at least two independent rows to
    agree before trusting a match -- load-bearing for the two callers
    testing genuinely ARBITRARY candidates (other metrics already on the
    grid, or sibling catalog metrics never selected onto it), where a
    single-row coincidental match is a real risk _TOLERANCE alone can't
    rule out. app.services.mstr_extractor._reconstruct_via_indicator_attributes
    passes min_rows=1: a KPI card is inherently one row (there's no second
    row to ever get), and its candidates aren't arbitrary metric values --
    they're integer row-counts independently self-verified (summing to
    that table's own true total) before ever reaching here, tested against
    a target value that, live-verified, carries 10 significant digits
    ("Retention Rate" = 0.9253438114) -- a coincidental match at
    _TOLERANCE's 1e-6 relative precision against that many digits is not a
    realistic risk the way it would be for an arbitrary, low-precision
    metric pair.

    Returns one entry per requested name:
    {metric_id, metric_name, status: "exact" | "ambiguous" | "not_found",
     formula: str | None, candidates: list[str]}
    "ambiguous" means more than one candidate matched equally well across
    the whole sample -- reported as-is, never silently collapsed to a
    single guess.
    """
    if len(raw_rows) < min_rows:
        return [
            {"metric_id": None, "metric_name": name, "status": "not_found", "formula": None, "candidates": []}
            for name in derived_metric_names
        ]

    by_name = {m["name"]: i for i, m in enumerate(metrics) if m.get("name")}
    columns: dict[str, list[float]] = {}
    for name, idx in by_name.items():
        try:
            columns[name] = [float(row[idx]) for row in raw_rows]
        except (TypeError, ValueError, IndexError):
            continue

    for name, vals in (extra_columns or {}).items():
        if name not in columns and len(vals) == len(raw_rows):
            columns[name] = vals

    results = []
    for target_name in derived_metric_names:
        target_id = next((m["id"] for m in metrics if m.get("name") == target_name), None)
        target_vals = columns.get(target_name)
        if target_vals is None:
            results.append(
                {"metric_id": target_id, "metric_name": target_name, "status": "not_found", "formula": None, "candidates": []}
            )
            continue

        # Two DIFFERENTLY-LABELED candidates can compute the exact same
        # value sequence -- e.g. two mutually-exclusive 0/1 indicator
        # columns ("Expirycount"/"Renewalcount") mean "[Renewalcount=1] /
        # [Expirycount=1]" and "[Expirycount=0] / [Renewalcount=0]" are
        # literally the same division on the same numbers, just reached
        # through complementary column labels (live-verified: "Retention
        # Rate", where this collapsed what should have been a clean
        # "exact" match into a false "ambiguous" before this dedup existed
        # -- two labels for the one real answer isn't genuine ambiguity,
        # there's nothing about the DATA that could ever tell them apart).
        # Deduped by the computed value tuple, not the label text -- first
        # label seen for a given value sequence is the one kept.
        matches: list[str] = []
        seen_computed: set[tuple] = set()

        def _record(formula_text: str, computed: list) -> None:
            if not _values_close(target_vals, computed):
                return
            key = tuple(computed)
            if key in seen_computed:
                return
            seen_computed.add(key)
            matches.append(formula_text)

        other_names = [n for n in columns if n != target_name]
        for a_name in other_names:
            for formula_text, computed in _single_candidates(a_name, columns[a_name]):
                _record(formula_text, computed)
            for formula_text, computed in _complement_candidates(a_name, columns[a_name]):
                _record(formula_text, computed)
            for b_name in other_names:
                if a_name == b_name:
                    continue
                for formula_text, computed in _candidates_for_pair(a_name, columns[a_name], b_name, columns[b_name]):
                    _record(formula_text, computed)

        if not matches:
            status, formula = "not_found", None
        elif len(matches) == 1:
            status, formula = "exact", matches[0]
        else:
            status, formula = "ambiguous", None

        results.append(
            {"metric_id": target_id, "metric_name": target_name, "status": status, "formula": formula, "candidates": matches}
        )

    return results
