"""UI and display configuration (systems, colours, methods, graph defaults). Nothing here is hard-wired
in code: edit ui_config.json, or point LINEAGEIQ_UI_CONFIG at your own JSON file (merged over the defaults)."""

from __future__ import annotations

import json
import os
from pathlib import Path

_DEFAULT = Path(__file__).with_name("ui_config.json")


def load() -> dict:
    cfg = json.loads(_DEFAULT.read_text(encoding="utf-8"))
    extra = os.environ.get("LINEAGEIQ_UI_CONFIG", "")
    if extra and Path(extra).exists():
        for k, v in json.loads(Path(extra).read_text(encoding="utf-8")).items():
            cfg[k] = {**cfg[k], **v} if isinstance(v, dict) and isinstance(cfg.get(k), dict) else v
    return _named_other(cfg)


OTHER = "Other"


def other_name() -> str:
    """The name the user gave the 'other' system (Settings → Other system), e.g. Looker or Qlik."""
    return (os.environ.get("OTHER_SYSTEM_NAME") or "").strip() or OTHER


def _named_other(cfg: dict) -> dict:
    name = other_name()
    if name == OTHER:
        return cfg
    for s in cfg.get("systems", []):
        if s["name"] == OTHER:
            s["name"] = name
    for p in cfg.get("pairs", []):
        for k in ("source", "target"):
            if p[k] == OTHER:
                p[k] = name
        p["label"] = p["label"].replace(f"→ {OTHER}", f"→ {name}")
    return cfg


def system_names(cfg: dict | None = None) -> list[str]:
    return [s["name"] for s in sorted((cfg or load())["systems"], key=lambda s: s["order"])]


def system_order(cfg: dict | None = None) -> dict[str, int]:
    return {s["name"]: s["order"] for s in (cfg or load())["systems"]}


def inferred_methods(cfg: dict | None = None) -> list[str]:
    return [m["id"] for m in (cfg or load())["methods"] if m["inferred"]]
