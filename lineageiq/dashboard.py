"""Numbers for the dashboard tab: estate size, link quality, review backlog and end-to-end coverage."""

from __future__ import annotations

import networkx as nx
import pandas as pd

from . import schema as S
from .graph import TABLE_TYPES, to_networkx

BINS = [("0.60-0.69", 0.60, 0.70), ("0.70-0.79", 0.70, 0.80), ("0.80-0.89", 0.80, 0.90),
        ("0.90-0.99", 0.90, 1.00), ("1.00", 1.00, 1.01)]


def _pct(a: int, b: int) -> float:
    return round(100 * a / b, 1) if b else 0.0


def compute(nodes: pd.DataFrame, edges: pd.DataFrame, cmap: pd.DataFrame, evidence: pd.DataFrame,
            profiles: pd.DataFrame) -> dict:
    is_table = nodes.node_type.isin(TABLE_TYPES)
    from .ui_config import load, system_names
    ui = load()
    systems = system_names(ui)
    start_sys = {x["name"] for x in ui["systems"] if x.get("impact_start")}
    impact_types = tuple(ui["impact_node_types"])
    estate = [{"system": s,
               "tables": int(((nodes.system == s) & is_table).sum()),
               "columns": int(((nodes.system == s) & nodes.node_type.str.endswith(("column", "measure"))).sum())}
              for s in systems]
    live = edges[edges.status.isin(S.LIVE_STATUSES) & (edges.level == "column")]
    by_method = live.groupby("method").size().sort_values(ascending=False)
    hist = [{"bucket": n, "links": int(((live.confidence >= lo) & (live.confidence < hi)).sum())} for n, lo, hi in BINS]
    status = edges[edges.level == "column"].groupby("status").size()

    g = to_networkx(nodes, edges, "column")
    visuals = [n for n, d in g.nodes(data=True) if d["node_type"] == "pbi_visual"]
    traced = [v for v in visuals if any(g.nodes[a]["system"] in start_sys for a in nx.ancestors(g, v))]
    oracle_cols = [n for n, d in g.nodes(data=True) if d["system"] in start_sys]
    used = [c for c in oracle_cols if any(g.nodes[x]["node_type"] in impact_types
                                          for x in nx.descendants(g, c))]
    unused = sorted(set(oracle_cols) - set(used))
    names = dict(zip(nodes.node_id, nodes.name))
    parent = dict(zip(nodes.node_id, nodes.parent_id))
    pending = cmap[cmap.status == S.REVIEW].sort_values("confidence", ascending=False)
    flow = live.assign(src=live.source_node.map(lambda n: nodes.set_index("node_id").system.get(n, "")),
                       tgt=live.target_node.map(lambda n: nodes.set_index("node_id").system.get(n, "")))
    flows = flow.groupby(["src", "tgt"]).size().reset_index(name="links")
    ev = evidence.effect.value_counts().to_dict() if len(evidence) else {}
    return {
        "kpis": {
            "tables": int(is_table.sum()), "columns": int(nodes.node_type.str.endswith(("column", "measure")).sum()),
            "live_links": int(len(live)), "pending_review": int(len(pending)),
            "visual_trace_pct": _pct(len(traced), len(visuals)), "visuals": len(visuals), "visuals_traced": len(traced),
            "source_usage_pct": _pct(len(used), len(oracle_cols)), "source_columns": len(oracle_cols),
            "avg_confidence": round(float(live.confidence.mean()), 2) if len(live) else 0.0,
        },
        "estate": estate,
        "links_by_method": [{"method": m, "links": int(n)} for m, n in by_method.items()],
        "confidence": hist,
        "status": [{"status": k, "links": int(v)} for k, v in status.items()],
        "flows": flows.to_dict("records"),
        "unused_source_columns": [{"table": names.get(parent.get(c, ""), ""), "column": names.get(c, c)} for c in unused[:10]],
        "unused_total": len(unused),
        "pending": [{"map_id": r.map_id, "source": f"{r.source_table}.{r.source_column}", "target": f"{r.tgt_table}.{r.tgt_column}",
                     "method": r.method, "confidence": float(r.confidence)} for r in pending.head(6).itertuples()],
        "sample_data": {"columns_profiled": int(len(profiles)), "evidence": {k: int(v) for k, v in ev.items()}},
    }
