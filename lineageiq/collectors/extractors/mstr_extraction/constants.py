NA_NOT_EXPOSED = ""


_REQUEST_TIMEOUT = (10, 120)

# Instance-creation calls (report/dossier/document/cube "instances" POSTs, and the
# per-visualization GET that executes it) run the underlying query server-side
# before any response bytes come back at all -- confirmed live: a large report
# timed out at the read-status line of _REQUEST_TIMEOUT, i.e. pure server-side
# execution time, not a slow data transfer. These get a longer read timeout.
# Bumped from 300s to 900s after a genuinely complex multi-fact-table report
# (many joins -- real Intelligence Server query time, same root cause as
# above) still exceeded 300s on both the initial attempt and the one retry
# _instance_request gives it. Free for every other, fast report -- this is
# only a ceiling, not an added delay -- and getting the complete metadata for
# a slow-but-legitimate report beats it coming back as a partial/errored row.
_INSTANCE_REQUEST_TIMEOUT = (10, 900)


_EMBEDDED_DERIVED_METRIC_NOTE = (
    "N/A — embedded derived metric (defined inline within this report/dossier, not saved as its own "
    "catalog object); MicroStrategy computes this in its Analytical Engine from other metrics, not as "
    "a query against one table/column, and doesn't expose that expression via this environment's REST "
    "API (checked: the object API, the parent's own definition, the instance/execution response, and "
    "the generated SQL all omit it). Automatic data-driven reconstruction was also attempted, both "
    "against this report/visualization's own metrics and against every other metric on the same "
    "dataset — see app.services.formula_reconstruction — and found no candidate that safely reproduces "
    "this metric's values, so this stays a genuine gap rather than a guess."
)


_UNCACHED = object()


_FORMULA_NOT_FOUND = object()


CUBE_SUBTYPES = (779, 776, 777, 780)
