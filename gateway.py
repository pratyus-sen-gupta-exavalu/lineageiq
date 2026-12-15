"""Multi-user front door for a shared deployment (Databricks Apps).

    uvicorn gateway:app --host 0.0.0.0 --port 8000

The app keeps its connection, drafts and settings for ONE person (one active connection, one open draft). To share a
deployment without changing that, every signed-in user gets a private copy of the app (`server:app`) in its own process,
with its own saved connections, .env and Power BI sign-in cache (see lineageiq/userstate.py). This gateway starts the
copy on the first request, forwards every request to it, saves the user's files after changes, and stops copies that
have been idle. Databricks Apps puts the signed-in user in the X-Forwarded-Email header; a request without it (for
example a local run) is treated as one shared user. Locally `uvicorn server:app` still works exactly as before.

Settings (environment): LINEAGEIQ_STATE_DIR, LINEAGEIQ_SECRET_KEY, LINEAGEIQ_MAX_USERS (default 8 live copies),
LINEAGEIQ_IDLE_MINUTES (default 45).
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from lineageiq import secrets_box
from lineageiq.userstate import UserState, user_id

log = logging.getLogger("lineageiq.gateway")
ROOT = Path(__file__).resolve().parent
MAX_USERS = int(os.environ.get("LINEAGEIQ_MAX_USERS", "8") or 8)
IDLE_SECONDS = float(os.environ.get("LINEAGEIQ_IDLE_MINUTES", "45") or 45) * 60
START_TIMEOUT = 120
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding",
       "upgrade", "host", "content-length"}
USER_HEADERS = ("x-forwarded-email", "x-forwarded-preferred-username", "x-forwarded-user")
# The user's name is trusted only behind Databricks' own proxy, which sets and overwrites the header. Anywhere else the header
# could be forged, so it is ignored and everybody is one shared user (set LINEAGEIQ_TRUST_PROXY=1 behind your own sign-in proxy).
BEHIND_PROXY = bool(os.environ.get("DATABRICKS_APP_NAME")) or os.environ.get("LINEAGEIQ_TRUST_PROXY") == "1"
SAVES_FILES = ("/api/connections", "/api/settings")  # requests that can change a user's private files

state = UserState()


@dataclass
class Worker:
    uid: str
    port: int
    proc: subprocess.Popen
    last_used: float = field(default_factory=time.time)
    inflight: int = 0

    def alive(self) -> bool:
        return self.proc.poll() is None


workers: dict[str, Worker] = {}
locks: dict[str, asyncio.Lock] = {}
client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spawn(uid: str) -> Worker:
    d = state.user_dir(uid)
    port = _free_port()
    env = {**os.environ,
           "LINEAGEIQ_ENV_FILE": str(d / ".env"),
           "LINEAGEIQ_CONNECTIONS_DIR": str(d / "connections"),
           "PBI_TOKEN_CACHE": str(d / "pbi_token_cache.bin"),
           "LINEAGEIQ_OWNER": uid,  # this user's drafts and working tables are stored apart from everybody else's
           "PYTHONUNBUFFERED": "1"}
    env.pop("ACTIVE_CONNECTION", None)  # each user's own .env names their active connection
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port),
                             "--log-level", "warning"], cwd=str(ROOT), env=env)
    return Worker(uid, port, proc)


async def _wait_ready(w: Worker) -> None:
    end = time.time() + START_TIMEOUT
    while time.time() < end:
        if not w.alive():
            raise RuntimeError("The app process for this user stopped while starting.")
        try:
            r = await client.get(f"http://127.0.0.1:{w.port}/api/health", timeout=3)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.4)
    raise RuntimeError("The app process for this user did not start in time.")


def _stop(w: Worker) -> None:
    try:
        state.push(w.uid)
    finally:
        if w.alive():
            w.proc.terminate()
            try:
                w.proc.wait(10)
            except subprocess.TimeoutExpired:
                w.proc.kill()


async def _worker(uid: str) -> Worker:
    lock = locks.setdefault(uid, asyncio.Lock())
    async with lock:
        w = workers.get(uid)
        if w and w.alive():
            return w
        if len([x for x in workers.values() if x.alive()]) >= MAX_USERS:  # make room: the longest idle copy goes
            idle = sorted((x for x in workers.values() if x.alive() and x.inflight == 0), key=lambda x: x.last_used)
            if not idle:
                raise RuntimeError("Too many people are using the app right now. Try again in a minute.")
            await asyncio.to_thread(_stop, idle[0])
            workers.pop(idle[0].uid, None)
        await asyncio.to_thread(state.restore, uid)
        w = await asyncio.to_thread(_spawn, uid)
        workers[uid] = w
        try:
            await _wait_ready(w)
        except Exception:
            workers.pop(uid, None)
            await asyncio.to_thread(_stop, w)
            raise
        return w


async def _reaper() -> None:
    while True:
        await asyncio.sleep(60)
        for uid, w in list(workers.items()):
            if not w.alive():
                workers.pop(uid, None)
            elif w.inflight == 0 and time.time() - w.last_used > IDLE_SECONDS:
                workers.pop(uid, None)
                await asyncio.to_thread(_stop, w)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if os.environ.get("DATABRICKS_APP_NAME") and not secrets_box.enabled():
        log.warning("LINEAGEIQ_SECRET_KEY is not set: tokens in saved connections are stored without encryption.")
    task = asyncio.create_task(_reaper())
    yield
    task.cancel()
    for w in list(workers.values()):
        await asyncio.to_thread(_stop, w)
    await client.aclose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def who(request: Request) -> str:
    if not BEHIND_PROXY:
        return ""
    for h in USER_HEADERS:
        if request.headers.get(h):
            return request.headers[h]
    return ""


@app.get("/_gateway/health", include_in_schema=False)
def gateway_health():
    return {"status": "ok", "users": len([w for w in workers.values() if w.alive()])}


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"], include_in_schema=False)
async def forward(path: str, request: Request):
    name = who(request)
    if BEHIND_PROXY and not name:  # the platform always adds the signed-in user: no name means it did not come through it
        if request.method == "GET" and path in ("api/health", ""):
            return JSONResponse({"status": "ok"})
        return JSONResponse({"detail": "Sign in through Databricks to use this app."}, status_code=401)
    uid = user_id(name)
    try:
        w = await _worker(uid)
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=503)
    w.inflight += 1
    w.last_used = time.time()
    release = True
    try:
        url = f"http://127.0.0.1:{w.port}/{path}"
        headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
        body = await request.body()
        req = client.build_request(request.method, url, params=request.query_params, headers=headers, content=body)
        up = await client.send(req, stream=True)
        out = {k: v for k, v in up.headers.items() if k.lower() not in HOP}
        changes_files = request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith(SAVES_FILES)
        if changes_files:  # small JSON answers: save the user's files before replying
            data = b"".join([c async for c in up.aiter_raw()])  # still compressed, as the headers say
            await up.aclose()
            if up.status_code < 400:
                await asyncio.to_thread(state.push, uid)
            return Response(data, status_code=up.status_code, headers=out)

        async def done() -> None:
            await up.aclose()
            w.inflight -= 1
            w.last_used = time.time()

        release = False
        return StreamingResponse(up.aiter_raw(), status_code=up.status_code, headers=out, background=BackgroundTask(done))
    except httpx.HTTPError as e:
        return JSONResponse({"detail": f"The app process for this user is not reachable: {e}"}, status_code=502)
    finally:
        if release:
            w.inflight -= 1
