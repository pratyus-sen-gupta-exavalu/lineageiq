"""Exporters: one function, `export_lineage`, for every format the export panel offers."""

from __future__ import annotations

import pandas as pd

from ..config import Config
from . import collibra, jsonexp, openlineage, pdfexp, purview
from .common import LEVELS, Result, select

FORMATS = {
    "json": ("JSON", jsonexp.export),
    "openlineage": ("OpenLineage events", openlineage.export),
    "pdf": ("PDF (diagram + table)", pdfexp.export),
    "purview": ("Microsoft Purview", purview.export),
    "collibra": ("Collibra", collibra.export),
}


def export_lineage(nodes: pd.DataFrame, edges: pd.DataFrame, level: str, fmt: str, cfg: Config | None = None,
                   start: str | None = None, direction: str = "both") -> Result:
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {sorted(FORMATS)}")
    sub_nodes, sub_edges = select(nodes, edges, level, start, direction)
    res = FORMATS[fmt][1](sub_nodes, sub_edges, level, cfg)
    if sub_edges.empty:
        res.notes.insert(0, "no live links matched; the export is empty")
    return res


__all__ = ["export_lineage", "FORMATS", "LEVELS", "Result"]
