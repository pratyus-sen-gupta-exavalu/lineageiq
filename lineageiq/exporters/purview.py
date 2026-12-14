"""Microsoft Purview: Atlas entity payload for POST /datamap/api/atlas/v2/entity/bulk.

Existing assets are referenced by typeName + qualifiedName (so they must match what Purview scanned);
only the lineage processes are created. Qualified-name patterns and type names are configurable
(EXPORT_CONFIG -> "purview") because they differ per tenant; the defaults below are assumptions to check.
"""

from __future__ import annotations

import json

from ..config import Config
from .common import Result, describe

DEFAULTS = {
    "oracle": {
        "table_type": "oracle_table", "column_type": "oracle_table_column",
        "table_qn": "oracle://{host}/{service}/{schema}/{table}", "column_qn": "oracle://{host}/{service}/{schema}/{table}#{column}",
        "host": "oracle-host", "service": "ORCL",
    },
    "databricks": {
        "table_type": "databricks_table", "column_type": "databricks_table_column",
        "table_qn": "databricks://{host}/{catalog}/{schema}/{table}", "column_qn": "databricks://{host}/{catalog}/{schema}/{table}#{column}",
        "host": "workspace.azuredatabricks.net",
    },
    "powerbi": {
        "table_type": "powerbi_table", "column_type": "powerbi_column",
        "table_qn": "powerbi://{workspace}/{dataset}/{table}", "column_qn": "powerbi://{workspace}/{dataset}/{table}#{column}",
        "workspace": "workspace",
    },
}
SYSTEM_KEY = {"Oracle": "oracle", "Databricks": "databricks", "Power BI": "powerbi"}


def _conf(cfg: Config | None) -> dict:
    user = (cfg.export_config.get("purview", {}) if cfg else {}) or {}
    return {k: {**v, **user.get(k, {})} for k, v in DEFAULTS.items()}


def _qn(conf: dict, a, column: bool) -> tuple[str, str]:
    c = conf[SYSTEM_KEY[a.system]]
    path = a.path
    fields = {**c, "table": a.table, "column": a.column, "schema": path[-1] if path else "",
              "catalog": path[0] if len(path) > 1 else "", "dataset": path[0] if path else ""}
    if SYSTEM_KEY[a.system] == "oracle":
        fields["schema"] = path[0] if path else ""
    tpl = c["column_qn" if column else "table_qn"]
    return c["column_type" if column else "table_type"], tpl.format(**fields)


def _ref(typ: str, qn: str) -> dict:
    return {"typeName": typ, "uniqueAttributes": {"qualifiedName": qn}}


def export(nodes, edges, level: str, cfg: Config | None = None) -> Result:
    d = describe(nodes)
    conf = _conf(cfg)
    notes: list[str] = []
    procs: list[dict] = []
    skipped = 0
    supported = set(SYSTEM_KEY)

    if level == "table":
        for e in edges.itertuples():
            a, b = d(e.source_node), d(e.target_node)
            if a.kind != "table" or b.kind != "table" or not {a.system, b.system} <= supported:
                skipped += 1
                continue
            (ta, qa), (tb, qb) = _qn(conf, a, False), _qn(conf, b, False)
            procs.append({"typeName": "Process", "attributes": {
                "name": f"{a.label} -> {b.label}", "qualifiedName": f"lineageiq://process/{e.source_node}>{e.target_node}",
                "inputs": [_ref(ta, qa)], "outputs": [_ref(tb, qb)]}})
    else:
        groups: dict[tuple[str, str], list] = {}
        for e in edges.itertuples():
            a, b = d(e.source_node), d(e.target_node)
            if a.kind != "column" or b.kind != "column" or not {a.system, b.system} <= supported:
                skipped += 1
                continue
            ka, kb = a.node_id.rsplit(".", 1)[0], b.node_id.rsplit(".", 1)[0]
            if ka == kb:  # a measure derived inside one table is not lineage between datasets
                skipped += 1
                continue
            groups.setdefault((ka, kb), []).append((a, b))
        for (_, _), pairs in groups.items():
            a0, b0 = pairs[0]
            (ta, qa), (tb, qb) = _qn(conf, a0, False), _qn(conf, b0, False)
            mapping = [{"DatasetMapping": {"Source": qa, "Sink": qb},
                        "ColumnMapping": [{"Source": a.column, "Sink": b.column} for a, b in pairs]}]
            procs.append({"typeName": "Process", "attributes": {
                "name": f"{a0.label.rsplit('.', 1)[0]} -> {b0.label.rsplit('.', 1)[0]}",
                "qualifiedName": f"lineageiq://process/{qa}>{qb}",
                "inputs": [_ref(ta, qa)], "outputs": [_ref(tb, qb)], "columnMapping": json.dumps(mapping)}})
    if skipped:
        notes.append(f"{skipped} edge(s) skipped (not between Oracle, Databricks or Power BI {level}s)")
    notes.append("Qualified names use EXPORT_CONFIG 'purview' templates; check them against assets scanned in your Purview")
    body = {"entities": procs}
    return Result(json.dumps(body, indent=2).encode(), f"lineageiq_purview_{level}.json", "application/json", notes)
