"""Collectors fill the raw metadata tables.

A collector is anything with `collect() -> dict[str, DataFrame]` whose keys are table names
from `lineageiq.schema.TABLES`. To reuse an existing extractor (for example Source IQ's Power BI
code), wrap it in a small class with that method and register it in `pipeline.default_collectors`.
"""

from __future__ import annotations

from typing import Protocol

import pandas as pd


def source_collector(cfg):
    """The collector of the connection's source database: Oracle, or any SQL database through SQLAlchemy."""
    if cfg.oracle_dsn:
        from .oracle import OracleCollector

        return OracleCollector(cfg)
    from .sqlsource import SqlSourceCollector

    return SqlSourceCollector(cfg)


class Collector(Protocol):
    def collect(self) -> dict[str, pd.DataFrame]: ...
