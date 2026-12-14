"""Pluggable LLM clients: Mosaic AI (Databricks), OpenAI, Gemini, or an offline heuristic."""

from __future__ import annotations

import json
import re
from typing import Protocol

from ..config import Config


class LLMClient(Protocol):
    name: str

    def complete_json(self, system: str, user: str) -> dict: ...


def matches_of(resp) -> list[dict]:
    """The list of matches in an AI answer, whatever shape it came in: {"matches": [...]}, a bare list, or one object."""
    if isinstance(resp, dict):
        resp = resp.get("matches", [resp] if resp.get("target") else [])
    return [m for m in resp if isinstance(m, dict)] if isinstance(resp, list) else []


def _extract_json(text: str) -> dict:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        m = re.search(r"\{.*\}", text or "", re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    return {}


class OpenAICompatClient:
    """Any OpenAI-compatible chat endpoint: Mosaic AI Model Serving, OpenAI, Gemini."""

    def __init__(self, client, model: str, name: str) -> None:
        self.client, self.model, self.name = client, model, name

    def complete_json(self, system: str, user: str) -> dict:
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:
            r = self.client.chat.completions.create(
                model=self.model, messages=msgs, temperature=0,
                response_format={"type": "json_object"},
            )
        except Exception:  # some endpoints reject response_format
            r = self.client.chat.completions.create(model=self.model, messages=msgs, temperature=0)
        return _extract_json(r.choices[0].message.content)


_MEM_LLMS: dict = {}


class CachingLLM:
    """Remembers answers by prompt, so a refresh over unchanged metadata makes no LLM calls.
    Kept on disk under LINEAGEIQ_CACHE_DIR (default .lineageiq_cache) as one JSON file per provider/model."""

    def __init__(self, inner, path) -> None:
        import threading

        self.inner, self.name, self.path = inner, inner.name, path
        self._lock = threading.Lock()
        try:  # path None: answers are remembered in memory only, nothing is written to disk
            self._mem: dict[str, dict] = json.loads(path.read_text(encoding="utf-8")) if path else {}
        except (OSError, ValueError):
            self._mem = {}

    def complete_json(self, system: str, user: str) -> dict:
        import hashlib

        key = hashlib.sha256(f"{system}\x00{user}".encode()).hexdigest()
        with self._lock:
            if key in self._mem:
                return self._mem[key]
        out = self.inner.complete_json(system, user)
        if out:  # never cache an empty (failed) answer
            with self._lock:
                self._mem[key] = out
                try:
                    if self.path:
                        self.path.parent.mkdir(parents=True, exist_ok=True)
                        self.path.write_text(json.dumps(self._mem), encoding="utf-8")
                except OSError:
                    pass
        return out


def _raw_llm(cfg: Config) -> LLMClient:
    import os

    from .. import settings as SET

    p = cfg.llm_provider.lower()
    model = cfg.llm_model or SET.LLM_MODEL_DEFAULTS.get(p, "")
    if p == "mosaic":
        from databricks.sdk import WorkspaceClient

        return OpenAICompatClient(WorkspaceClient().serving_endpoints.get_open_ai_client(), model, "mosaic")
    if p in SET.LLM_KEY_NAMES:
        from openai import OpenAI

        key = os.environ.get(SET.LLM_KEY_NAMES[p], "")
        if not key:
            raise RuntimeError(f"{SET.LLM_KEY_NAMES[p]} is not set (Settings > LLM)")
        kw = {"base_url": SET.LLM_BASE_URLS[p]} if p in SET.LLM_BASE_URLS else {}
        return OpenAICompatClient(OpenAI(api_key=key, **kw), model, p)
    from .heuristic import HeuristicLLM

    return HeuristicLLM()


def get_llm(cfg: Config) -> LLMClient:
    from pathlib import Path
    import os

    llm = _raw_llm(cfg)
    if llm.name.startswith("heuristic") or os.environ.get("LINEAGEIQ_LLM_CACHE", "on").lower() in ("off", "0", "false"):
        return llm
    d = os.environ.get("LINEAGEIQ_CACHE_DIR", "off")
    safe = "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in f"{llm.name}-{getattr(llm, 'model', '')}")
    if d.lower() in ("", "off", "none"):  # no local files: one in-memory cache per provider/model for the life of the app
        if safe not in _MEM_LLMS:
            _MEM_LLMS[safe] = CachingLLM(llm, None)
        return _MEM_LLMS[safe]
    return CachingLLM(llm, Path(d) / f"llm-{safe}.json")
