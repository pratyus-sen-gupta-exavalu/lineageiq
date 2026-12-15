"""Where each user's private files live: their saved connections, their .env and their Power BI sign-in cache.

LINEAGEIQ_STATE_DIR decides:
  * unset                 a folder next to the app (.lineageiq_users, git-ignored): fine on one machine;
  * a normal folder       that folder (keep it on a persistent disk);
  * /Volumes/...          a Unity Catalog volume. A Databricks App's own disk is wiped on every restart, so the files are
                          worked on in a temporary folder and copied to the volume after every change and restored on the
                          next start. Reads and writes use the app's own identity (service principal), through the Files API.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger("lineageiq.userstate")


def user_id(email: str | None) -> str:
    """A folder-safe id for a user (their sign-in name); everybody without one shares the 'shared' id."""
    who = (email or "").strip().lower()
    return hashlib.sha256(who.encode("utf-8")).hexdigest()[:16] if who else "shared"


class UserState:
    def __init__(self, root: str | None = None, work: str | Path | None = None,
                 client: Callable[[], object] | None = None) -> None:
        root = (root if root is not None else os.environ.get("LINEAGEIQ_STATE_DIR", "")).strip()
        self.remote = root.startswith("/Volumes/")
        self.root = root.rstrip("/")
        base = Path(__file__).resolve().parent.parent
        if self.remote:
            self.work = Path(work or os.environ.get("LINEAGEIQ_WORK_DIR") or Path(tempfile.gettempdir()) / "lineageiq_users")
        else:
            self.work = Path(root) if root else Path(work or os.environ.get("LINEAGEIQ_WORK_DIR") or base / ".lineageiq_users")
        self._client = client
        self._lock = threading.Lock()
        self._pushed: dict[str, dict[str, str]] = {}

    def user_dir(self, uid: str) -> Path:
        d = self.work / uid
        (d / "connections").mkdir(parents=True, exist_ok=True)
        return d

    def _files(self):
        if self._client is None:
            from databricks.sdk import WorkspaceClient

            self._client = lambda: WorkspaceClient()
        return self._client().files

    def _remote(self, uid: str, rel: str = "") -> str:
        return f"{self.root}/{uid}" + (f"/{rel}" if rel else "")

    def _remote_files(self, files, uid: str) -> list[str]:
        out, todo = [], [self._remote(uid)]
        while todo:
            d = todo.pop()
            try:
                entries = list(files.list_directory_contents(d))
            except Exception:  # the user has no folder yet
                continue
            for e in entries:
                (todo if e.is_directory else out).append(e.path)
        return out

    def restore(self, uid: str) -> None:
        """Copy the user's files from the volume into the working folder (once per start of their session)."""
        d = self.user_dir(uid)
        if not self.remote:
            return
        try:
            files = self._files()
            prefix = self._remote(uid) + "/"
            for path in self._remote_files(files, uid):
                rel = path[len(prefix):] if path.startswith(prefix) else path.rsplit("/", 1)[-1]
                target = d / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(files.download(path).contents.read())
            self._pushed[uid] = self._hashes(d)
        except Exception as e:  # keep working on what is local; the next push retries
            log.warning("Could not restore saved connections from %s: %s", self.root, e)

    @staticmethod
    def _hashes(d: Path) -> dict[str, str]:
        return {p.relative_to(d).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in d.rglob("*") if p.is_file()}

    def push(self, uid: str) -> None:
        """Copy what changed in the working folder to the volume (and remove what the user deleted)."""
        if not self.remote:
            return
        with self._lock:
            d = self.user_dir(uid)
            now, before = self._hashes(d), self._pushed.get(uid, {})
            try:
                files = self._files()
                for rel, h in now.items():
                    if before.get(rel) != h:
                        files.upload(self._remote(uid, rel), io.BytesIO((d / rel).read_bytes()), overwrite=True)
                prefix = self._remote(uid) + "/"
                for path in self._remote_files(files, uid):
                    if path.startswith(prefix) and path[len(prefix):] not in now:
                        files.delete(path)
                self._pushed[uid] = now
            except Exception as e:
                log.warning("Could not save connections to %s: %s", self.root, e)
