"""Where metadata tables live: in memory (demo) or in Unity Catalog (Databricks).

CachedStore wraps either one: reads are served from memory after the first load (and fetched in
parallel), writes skip tables whose content has not changed. That is what keeps refresh and page
loads fast against a SQL warehouse, where every round trip costs a second or more.
"""

from __future__ import annotations

import math
import threading
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from .schema import APPEND_KEY, APPEND_ONLY, DOUBLE_COLUMNS, LIVE_ONLY, TABLES, col_type, ddl, table_name


class _Bulk:
    """Sequential read_many / write_many for stores that have no cache in front."""

    def read_many(self, names) -> dict[str, pd.DataFrame]:
        return {n: self.read(n) for n in names}

    def write_many(self, items: dict[str, pd.DataFrame]) -> list[str]:
        for n, df in items.items():
            self.write(n, df)
        return list(items)


class MemoryStore(_Bulk):
    """In-memory store for demo mode and tests."""

    def __init__(self) -> None:
        self._t: dict[str, pd.DataFrame] = {}

    def read(self, name: str) -> pd.DataFrame:
        df = self._t.get(name)
        return df.copy() if df is not None else pd.DataFrame(columns=TABLES[name])

    def write(self, name: str, df: pd.DataFrame) -> None:
        self._t[name] = df.reindex(columns=TABLES[name]).reset_index(drop=True)

    def append_missing(self, name: str, df: pd.DataFrame) -> int:
        """Append-only tables: add the rows of versions not stored yet (never replaces or removes rows)."""
        have, key = self.read(name), APPEND_KEY[name]
        new = df[~df[key].astype(str).isin(set(have[key].astype(str)))]
        if len(new):
            self._t[name] = pd.concat([have, new.reindex(columns=TABLES[name])], ignore_index=True) if len(have) else new.reindex(columns=TABLES[name]).reset_index(drop=True)
        return len(new)

    def snapshot(self, filename: str, data: bytes) -> str:
        self._t.setdefault("_snapshots", {})[filename] = data  # type: ignore[index]
        return f"memory://lineage_snapshots/{filename}"

    def query(self, sql: str) -> pd.DataFrame:  # pragma: no cover
        raise NotImplementedError("SQL is only available against Databricks")


class DatabricksStore(_Bulk):
    """Reads and writes `<catalog>.<schema>` tables through a SQL warehouse.

    Auth comes from the Databricks SDK default chain, so inside a Databricks App it uses the
    app's service principal and locally it uses your CLI profile or env vars. One connection is
    opened per thread and reused (opening one costs more than most queries).
    """

    def __init__(self, catalog: str, schema: str, warehouse_id: str, owner: str = "") -> None:
        from databricks.sdk.core import Config as SdkConfig

        self.catalog, self.schema, self.warehouse_id, self.owner = catalog, schema, warehouse_id, owner
        self._cfg = SdkConfig()
        self._local = threading.local()

    def _conn(self):
        from databricks import sql

        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = sql.connect(
                server_hostname=self._cfg.host.replace("https://", ""),
                http_path=f"/sql/1.0/warehouses/{self.warehouse_id}",
                credentials_provider=lambda: self._cfg.authenticate,
            )
        return c

    def _run(self, fn):
        try:
            with self._conn().cursor() as cur:
                return fn(cur)
        except Exception:  # a stale connection: reopen once
            self._local.conn = None
            with self._conn().cursor() as cur:
                return fn(cur)

    def _fq(self, name: str) -> str:
        return f"`{self.catalog}`.`{self.schema}`.`{table_name(name, self.owner)}`"

    def ensure_schema(self) -> None:
        """Create the schema and any missing tables. One SHOW TABLES when everything exists already
        (running ~20 CREATE ... IF NOT EXISTS statements one by one took ~8 s on every connect)."""
        stmts = ddl(self.catalog, self.schema, self.owner)

        def go(cur):
            try:
                cur.execute(f"SHOW TABLES IN `{self.catalog}`.`{self.schema}`")
                have = {str(r[1]).lower() for r in cur.fetchall()}
            except Exception:  # schema does not exist yet
                have = None
            names = [n for n in TABLES if n not in LIVE_ONLY]
            todo = stmts if have is None else [st for n, st in zip(names, stmts[1:]) if table_name(n, self.owner).lower() not in have]
            for stmt in todo:
                cur.execute(stmt)
            for n in sorted(LIVE_ONLY & (have or set())):  # Databricks metadata is read live, never copied
                cur.execute(f"DROP TABLE IF EXISTS {self._fq(n)}")
            if have:  # tables made by an older version: add the columns they are missing
                cur.execute(f"SELECT lower(table_name), lower(column_name) FROM `{self.catalog}`.information_schema.columns "
                            f"WHERE table_schema = '{self.schema}'")
                cols: dict[str, set] = {}
                for t, c in cur.fetchall():
                    cols.setdefault(t, set()).add(c)
                for n in names:
                    phys = table_name(n, self.owner).lower()
                    miss = [c for c in TABLES[n] if phys in cols and c.lower() not in cols[phys]]
                    if miss:
                        cur.execute(f"ALTER TABLE {self._fq(n)} ADD COLUMNS ("
                                    + ", ".join(f"`{c}` {col_type(c)}" for c in miss) + ")")
        self._run(go)

    def query(self, sql: str) -> pd.DataFrame:
        def go(cur):
            cur.execute(sql)
            return cur.fetchall(), [d[0] for d in cur.description]
        rows, cols = self._run(go)
        return pd.DataFrame([list(r) for r in rows], columns=cols)

    def read(self, name: str) -> pd.DataFrame:
        return self.query(f"SELECT * FROM {self._fq(name)}")

    def _inserts(self, name: str, df: pd.DataFrame, max_bytes: int = 900_000) -> list[str]:
        """Multi-row INSERT statements of up to ~1 MB each: executemany() sends one statement per row,
        which took minutes for a few thousand rows."""
        cols = TABLES[name]
        df = df.reindex(columns=cols)
        rows = ["(" + ", ".join(sql_literal(v, c in DOUBLE_COLUMNS) for c, v in zip(cols, r)) + ")"
                for r in df.itertuples(index=False, name=None)]
        head = f"INSERT INTO {self._fq(name)} VALUES "
        stmts, chunk, size = [], [], 0
        for r in rows:
            if chunk and size + len(r) > max_bytes:
                stmts.append(head + ", ".join(chunk))
                chunk, size = [], 0
            chunk.append(r)
            size += len(r) + 2
        if chunk:
            stmts.append(head + ", ".join(chunk))
        return stmts

    def write(self, name: str, df: pd.DataFrame) -> None:
        """Replace the table's rows."""
        if name in APPEND_ONLY:
            raise PermissionError(f"{name} is append-only")
        stmts = self._inserts(name, df)

        def go(cur):
            # the first chunk replaces the rows in one atomic statement (all of them, for tables under ~1 MB)
            if not stmts:
                cur.execute(f"DELETE FROM {self._fq(name)}")
                return
            cur.execute(stmts[0].replace("INSERT INTO ", "INSERT OVERWRITE ", 1))
            for st in stmts[1:]:
                cur.execute(st)
        self._run(go)

    def append_missing(self, name: str, df: pd.DataFrame) -> int:
        """Append-only tables: INSERT the rows of versions Databricks does not have yet. Safe to repeat
        (a restart re-pushes the local copy) and never replaces or deletes a row."""
        key = APPEND_KEY[name]
        have = set(self.query(f"SELECT DISTINCT CAST(`{key}` AS STRING) AS v FROM {self._fq(name)}").v.astype(str))
        new = df[~df[key].astype(str).isin(have)]
        stmts = self._inserts(name, new) if len(new) else []

        def go(cur):
            for st in stmts:
                cur.execute(st)
        self._run(go)
        return len(new)

    def snapshot(self, filename: str, data: bytes) -> str:
        """Write a JSON snapshot into the Unity Catalog volume <catalog>.<schema>.lineage_snapshots.
        The warehouse writes the file itself (INSERT OVERWRITE DIRECTORY ... USING TEXT): no file upload from
        this machine, so no Files API token scope or direct storage access is needed. Each version gets its own
        folder, e.g. /Volumes/<catalog>/<schema>/lineage_snapshots/v1/ with one part-*.txt file of JSON."""
        vol = f"/Volumes/{self.catalog}/{self.schema}/lineage_snapshots"
        folder = f"{vol}/{filename.rsplit('.', 1)[0]}"

        def go(cur):
            cur.execute(f"CREATE VOLUME IF NOT EXISTS `{self.catalog}`.`{self.schema}`.`lineage_snapshots`")
            text = data.decode("utf-8").replace("\n", " ")  # one line: the text writer stores one row per line
            cur.execute(f"INSERT OVERWRITE DIRECTORY '{folder}' USING TEXT SELECT {sql_literal(text, False)} AS value")
        self._run(go)
        return folder + "/"


def sql_literal(v, numeric: bool) -> str:
    """A Databricks SQL literal. Strings escape backslash and quote (Spark's default string-literal rules)."""
    if v is None or (isinstance(v, float) and not math.isfinite(v)) or (not isinstance(v, str) and pd.isna(v)):
        return "NULL"
    if numeric:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return "NULL"
        return repr(f) if math.isfinite(f) else "NULL"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _fingerprint(df: pd.DataFrame) -> int:
    return int(pd.util.hash_pandas_object(df.astype(str), index=False).sum()) ^ len(df)


def _normalise(name: str, df: pd.DataFrame) -> pd.DataFrame:
    """Same column types whichever store a table came from: DOUBLE columns float, the rest str or None."""
    df = df.reindex(columns=TABLES[name]).reset_index(drop=True)
    for c in df.columns:
        if c in DOUBLE_COLUMNS:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df[c] = [None if v is None or (not isinstance(v, str) and pd.isna(v)) else str(v) for v in df[c]]
    return df


class LocalMirror:
    """A copy of every table on local disk (Parquet), so the app opens without waiting for the SQL warehouse."""

    def __init__(self, folder: str | Path) -> None:
        self.dir = Path(folder)

    def _path(self, name: str) -> Path:
        return self.dir / f"{name}.parquet"

    def has(self, name: str) -> bool:
        return self._path(name).exists()

    def remove(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)

    def read(self, name: str) -> pd.DataFrame:
        return _normalise(name, pd.read_parquet(self._path(name)))

    def write(self, name: str, df: pd.DataFrame) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(name).with_suffix(".tmp")
        _normalise(name, df).to_parquet(tmp, index=False)
        tmp.replace(self._path(name))  # atomic: a crash never leaves half a file

    # tables saved here but not yet pushed to the inner store; kept on disk so a restart pushes them
    # instead of letting an older inner-store copy overwrite them
    _lock = threading.Lock()

    def _dirty_file(self) -> Path:
        return self.dir / "_unsynced.txt"

    def dirty(self) -> set[str]:
        f = self._dirty_file()
        return {n for n in f.read_text(encoding="utf-8").split() if n in TABLES} if f.exists() else set()

    def set_dirty(self, name: str, on: bool) -> None:
        with self._lock:
            d = self.dirty()
            d = d | {name} if on else d - {name}
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self._dirty_file().with_suffix(".tmp")
            tmp.write_text(" ".join(sorted(d)), encoding="utf-8")
            tmp.replace(self._dirty_file())


class CachedStore:
    """Read cache plus change detection in front of another store.

    With a LocalMirror, reads come from local disk first and writes are saved locally at once and
    pushed to the inner store (Databricks) by one background writer, newest version per table wins.
    `sync()` then pulls anything that changed in Databricks meanwhile (e.g. edits from another machine).
    """

    def __init__(self, inner, workers: int = 6, mirror: LocalMirror | None = None) -> None:
        self.inner, self.workers, self.mirror = inner, workers, mirror
        self._cache: dict[str, pd.DataFrame] = {}
        self._fp: dict[str, int] = {}
        self._lock = threading.RLock()
        self._pending: dict[str, pd.DataFrame] = {}
        self._wake = threading.Condition(self._lock)
        self.sync_error = ""
        self._inflight = 0  # tables being pushed right now
        self._writer: threading.Thread | None = None
        self._ready = threading.Event()  # set once the inner store's schema exists
        if mirror is None:
            self._ready.set()
        else:  # copies kept by earlier versions of the app: Databricks metadata is now read live only
            for n in LIVE_ONLY:
                mirror.remove(n)

    def __getattr__(self, item):  # query, ensure_schema, catalog ... pass through
        return getattr(self.inner, item)

    # ---- reads ----------------------------------------------------------------
    def _load(self, name: str) -> pd.DataFrame:
        if name in LIVE_ONLY:  # not read yet in this run: empty until the live read fills it
            return pd.DataFrame(columns=TABLES[name])
        if self.mirror is not None and self.mirror.has(name):
            try:
                return self.mirror.read(name)
            except Exception:  # a damaged local file: fall back to the inner store
                pass
        df = _normalise(name, self._inner_read(name))
        if self.mirror is not None:
            self.mirror.write(name, df)
        return df

    def _inner_read(self, name: str) -> pd.DataFrame:
        try:
            return self.inner.read(name)
        except Exception as e:
            if "TABLE_OR_VIEW_NOT_FOUND" in str(e) or "SCHEMA_NOT_FOUND" in str(e):
                return pd.DataFrame(columns=TABLES[name])
            raise

    def read(self, name: str) -> pd.DataFrame:
        with self._lock:
            if name in self._cache:
                return self._cache[name].copy()
        df = self._load(name)  # no lock held while waiting on disk or the warehouse
        with self._lock:
            if name not in self._cache:
                self._cache[name], self._fp[name] = df, _fingerprint(df)
            return self._cache[name].copy()

    def read_many(self, names) -> dict[str, pd.DataFrame]:
        todo = [n for n in names if n not in self._cache]
        if len(todo) > 1:
            with ThreadPoolExecutor(min(self.workers, len(todo))) as ex:
                for n, df in zip(todo, ex.map(self._load, todo)):
                    with self._lock:
                        if n not in self._cache:
                            self._cache[n], self._fp[n] = df, _fingerprint(df)
        return {n: self.read(n) for n in names}

    def cached(self, name: str) -> bool:
        if name in LIVE_ONLY:
            return name in self._cache
        return name in self._cache or (self.mirror is not None and self.mirror.has(name))

    # ---- writes ---------------------------------------------------------------
    def write(self, name: str, df: pd.DataFrame) -> bool:
        """Returns False when the table was already identical and nothing was written."""
        df = _normalise(name, df) if self.mirror is not None else df.reindex(columns=TABLES[name]).reset_index(drop=True)
        fp = _fingerprint(df)
        with self._lock:
            if self._fp.get(name) == fp and name in self._cache:
                return False
        if name in LIVE_ONLY:  # held in memory for this run only
            pass
        elif self.mirror is None:
            self._push(name, df)
        else:
            self.mirror.set_dirty(name, True)  # before the file: a crash in between re-pushes, never loses
            self.mirror.write(name, df)
            with self._lock:
                self._pending[name] = df
                self._start_writer()
                self._wake.notify()
        with self._lock:
            self._cache[name], self._fp[name] = df, fp
        return True

    def _push(self, name: str, df: pd.DataFrame) -> None:
        if name in APPEND_ONLY:
            self.inner.append_missing(name, df)
        else:
            self.inner.write(name, df)

    def append(self, name: str, df: pd.DataFrame) -> None:
        """Add rows to an append-only table (saved lineage versions). The rows already there are kept as
        they are; a version that is stored already cannot be stored again."""
        if name not in APPEND_ONLY:
            raise ValueError(f"{name} is not an append-only table")
        cur, key = self.read(name), APPEND_KEY[name]
        dup = set(df[key].astype(str)) & set(cur[key].astype(str))
        if dup:
            raise PermissionError(f"{key} {', '.join(sorted(dup))} is already saved and cannot be changed.")
        full = pd.concat([cur, df.reindex(columns=TABLES[name])], ignore_index=True) if len(cur) else df
        self.write(name, full)

    def snapshot(self, filename: str, data: bytes) -> str:
        return self.inner.snapshot(filename, data)

    def write_many(self, items: dict[str, pd.DataFrame]) -> list[str]:
        written: list[str] = []
        with ThreadPoolExecutor(max(1, min(self.workers, len(items)))) as ex:
            for n, did in zip(items, ex.map(lambda kv: self.write(*kv), items.items())):
                if did:
                    written.append(n)
        return written

    def _start_writer(self) -> None:
        if self._writer is None or not self._writer.is_alive():
            self._writer = threading.Thread(target=self._write_loop, daemon=True)
            self._writer.start()

    def _write_loop(self) -> None:
        self._ready.wait()
        while True:
            with self._lock:
                while not self._pending:
                    if not self._wake.wait(timeout=30):
                        if not self._pending:
                            self._writer = None
                            return
                batch, self._pending = dict(self._pending), {}
                self._inflight = len(batch)
            try:
                with ThreadPoolExecutor(max(1, min(self.workers, len(batch)))) as ex:
                    list(ex.map(lambda kv: self._push(*kv), batch.items()))
                with self._lock:
                    for k in batch:
                        if k not in self._pending:  # a newer version is queued: stays marked
                            self.mirror.set_dirty(k, False)
                    self._inflight = 0
                self.sync_error = ""
            except Exception as e:  # keep the data: retry with the newest version later
                self.sync_error = f"Saving to Databricks failed (will retry): {e}"
                with self._lock:
                    for k, v in batch.items():
                        self._pending.setdefault(k, v)
                    self._inflight = 0
                time.sleep(10)

    @property
    def pending_writes(self) -> list[str]:
        with self._lock:
            return sorted(self._pending) + (["(uploading)"] if self._inflight else [])

    def flush(self, timeout: float = 300) -> bool:
        """Wait until the background writer has pushed everything (tests, shutdown)."""
        end = time.time() + timeout
        while time.time() < end:
            with self._lock:
                if not self._pending and not self._inflight:
                    return True
            time.sleep(0.2)
        return False

    # ---- background start-up work ---------------------------------------------
    def prepare(self) -> None:
        """Create missing tables in the inner store, queue local tables a previous run did not push yet,
        and let queued writes go out."""
        try:
            ensure = getattr(self.inner, "ensure_schema", None)
            if ensure:
                ensure()
        finally:
            if self.mirror is not None:
                for n in self.mirror.dirty():
                    if self.mirror.has(n):
                        with self._lock:
                            self._pending.setdefault(n, self.mirror.read(n))
                            self._start_writer()
                            self._wake.notify()
            self._ready.set()

    def sync(self, names) -> list[str]:
        """Pull tables that changed in the inner store since the local copy was made. Returns their names."""
        if self.mirror is None:
            return []
        changed = []
        unsynced = self.mirror.dirty()
        for n in names:
            if n in LIVE_ONLY or n in self.pending_writes or n in unsynced:  # live-only, or the local copy is newer
                continue
            remote = _normalise(n, self._inner_read(n))
            fp = _fingerprint(remote)
            with self._lock:
                if n in self._pending:
                    continue
                if self._fp.get(n) != fp:
                    self._cache[n], self._fp[n] = remote, fp
                    changed.append(n)
            self.mirror.write(n, remote)
        return changed

    def refresh(self, names) -> list[str]:
        """Re-read tables from the inner store: other people may have added rows (saved lineage is shared).
        Returns the names whose rows changed."""
        changed = []
        for n in names:
            if n in LIVE_ONLY or n in self.pending_writes:
                continue
            remote = _normalise(n, self._inner_read(n))
            fp = _fingerprint(remote)
            with self._lock:
                if self._fp.get(n) != fp:
                    self._cache[n], self._fp[n] = remote, fp
                    changed.append(n)
        return changed

    def invalidate(self) -> None:
        """Forget cached tables (they are re-read from the local copy or Databricks). Live-only Databricks
        metadata stays: it has no copy to re-read from."""
        with self._lock:
            for n in [n for n in self._cache if n not in LIVE_ONLY]:
                self._cache.pop(n, None)
                self._fp.pop(n, None)
