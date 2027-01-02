"""Backtests in their own process (off by default; desk only).

The desk, every bot, the page requests and the backtests used to share one Python process and one event loop, so a
backtest could only have a share of one CPU (replay.CPU_SHARE) and its work sat between the live bots' passes. With
this on, the desk starts a second process, the **replay worker**: the same terminal code, but only its backtest half.
It plays the backtests, the backtest queue, the stock ranking and the pick-time comparisons at full speed on its own
CPU. The desk passes the backtest pages' requests through to it (`PROXIED`) and keeps everything else: the bots,
orders, the settings, the scans.

* The worker **never orders**: `server_role.refuse_orders` refuses in it, it answers only the backtest routes, and only
  to the desk (a loopback port and a secret made at each start).
* It shares the desk's files: the SMA database (trades, runs, settings), the P&L log, the candle day cache. Nothing is
  copied. A backtest's trades are the same whichever process plays it (tests/test_replay_worker.py).
* Off, nothing changes: no process is started and no request is passed on.

The switch (`replay_worker.json` next to the SMA DB, or the `REPLAY_WORKER` secret = on | off, which wins) is read
when it is saved and at boot. It can be changed only while no backtest plays on either side. A worker that cannot
start, or keeps dying (`MAX_RESTARTS`), is given up for this run of the app and the desk plays backtests itself again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("sma.replay_worker")

ENV_FLAG = "PALTRA_REPLAY_WORKER"  # "1" in the worker process only
ENV_SECRET = "PALTRA_REPLAY_WORKER_SECRET"
ENV_PARENT = "PALTRA_REPLAY_WORKER_PARENT"
HEADER = "x-replay-worker"

#: Route prefixes the worker serves (the desk passes them on while the worker is on).
PROXIED = ("/api/replay", "/api/backtest-queue", "/api/stock-rank", "/api/trend-picks")
#: ... except these: they write a live bot's settings, which the desk itself must do (it knows the open positions).
DESK_ONLY = (re.compile(r"^/api/replay/runs/-?\d+/apply/?$"), re.compile(r"^/api/replay-worker(/|$)"))
PING = "/api/replay-worker/ping"
BUSY = "/api/replay-worker/busy"

START_TIMEOUT_SEC = 90.0
MAX_RESTARTS = 3
RESTART_WINDOW_SEC = 600.0
WATCH_SEC = 2.0
REQUEST_TIMEOUT_SEC = 120.0
#: A backtest's share of each real second in the worker (it has no live bot to leave room for).
CPU_SHARE = 0.95

STARTING_TEXT = "The backtest process is starting. Try again in a few seconds."
DOWN_TEXT = "The backtest process is not answering. It restarts by itself; try again in a few seconds."


def is_worker() -> bool:
    return os.environ.get(ENV_FLAG, "") == "1"


def secret() -> str:
    return os.environ.get(ENV_SECRET, "")


def proxied(path: str) -> bool:
    """A route the worker serves."""
    if any(rule.match(path) for rule in DESK_ONLY):
        return False
    return any(path == p or path.startswith(p + "/") for p in PROXIED)


def allowed_in_worker(path: str) -> bool:
    return path in (PING, BUSY) or proxied(path)


# ---------------------------------------------------------------------------------------------- the switch


def _path() -> Path:
    explicit = os.environ.get("REPLAY_WORKER_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("replay_worker.json")
    return Path("replay_worker.json")


def forced() -> bool | None:
    """The REPLAY_WORKER secret: True / False when set, None when the saved switch decides."""
    value = os.environ.get("REPLAY_WORKER", "").strip().lower()
    if value in ("on", "1", "true", "yes"):
        return True
    if value in ("off", "0", "false", "no"):
        return False
    return None


def saved() -> bool:
    try:
        return bool(json.loads(_path().read_text()).get("on"))
    except Exception:  # noqa: BLE001 - no file yet, or unreadable: off
        return False


def save(on: bool) -> None:
    path = _path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"on": bool(on)}))
    tmp.replace(path)


def wanted() -> bool:
    if is_worker():
        return False
    try:
        import server_role

        if not server_role.is_desk():
            return False
    except Exception:  # noqa: BLE001
        return False
    force = forced()
    return saved() if force is None else force


# ---------------------------------------------------------------------------------------------- the desk's side


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _module_name() -> str:
    """The terminal's module as this process imported it (`sma_terminal_main` in the image, `main` locally)."""
    return "sma_terminal_main" if "sma_terminal_main" in sys.modules else "main"


class Manager:
    """Starts, watches and talks to the worker. One per desk process."""

    def __init__(self) -> None:
        self.on = False  # the desk passes backtest requests on
        self.state = "off"  # off | starting | ready | down | failed
        self.error = ""
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.restarts: list[float] = []
        self._secret = ""
        self._watch: asyncio.Task | None = None
        self._client = None
        self.on_give_up = None  # called once when the worker is given up (the desk takes backtests back)

    # -- lifecycle

    def _spawn(self) -> None:
        self.port = _free_port()
        self._secret = secrets.token_urlsafe(32)
        env = {**os.environ, ENV_FLAG: "1", ENV_SECRET: self._secret, ENV_PARENT: str(os.getpid())}
        # The worker's own stall tracer would only describe its backtests; the desk's is the one that matters.
        env.setdefault("STALL_TRACE", "off")
        cmd = [sys.executable, "-m", "uvicorn", f"{_module_name()}:app", "--host", "127.0.0.1", "--port", str(self.port),
               "--log-level", "warning", "--no-access-log"]
        self.proc = subprocess.Popen(cmd, env=env, cwd=str(Path(__file__).resolve().parent))  # noqa: S603
        self.started_at = time.monotonic()
        self.state = "starting"
        log.warning("replay worker started (pid %s, port %s)", self.proc.pid, self.port)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    async def start(self) -> None:
        """Turn the worker on. Returns at once; `state` says when it is ready."""
        if self.on:
            return
        self.on, self.error, self.restarts = True, "", []
        self._spawn()
        if self._watch is None or self._watch.done():
            self._watch = asyncio.create_task(self._watch_loop())

    async def stop(self) -> None:
        self.on = False
        self.state = "off"
        if self._watch is not None and not self._watch.done() and self._watch is not asyncio.current_task():
            self._watch.cancel()
        self._watch = None
        await asyncio.to_thread(self.stop_now)
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    def stop_now(self) -> None:
        """Blocking stop (also at app shutdown)."""
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass

    async def _ping(self) -> bool:
        try:
            status, _ = await self.call("GET", PING, timeout=2.0)
            return status == 200
        except Exception:  # noqa: BLE001
            return False

    async def _watch_loop(self) -> None:
        while self.on:
            await asyncio.sleep(WATCH_SEC)
            if not self.on:
                return
            if self.alive():
                if self.state != "ready":
                    if await self._ping():
                        self.state, self.error = "ready", ""
                    elif time.monotonic() - self.started_at > START_TIMEOUT_SEC:
                        self.error = "it did not answer in time"
                        await asyncio.to_thread(self.stop_now)
                continue
            # Dead (crashed, killed, or stopped above for not answering).
            code = self.proc.returncode if self.proc is not None else None
            now = time.monotonic()
            self.restarts = [t for t in self.restarts if now - t < RESTART_WINDOW_SEC] + [now]
            if len(self.restarts) > MAX_RESTARTS:
                self.error = f"the backtest process stopped {len(self.restarts)} times in a row (last exit code {code}); the desk plays backtests itself again"
                log.error("replay worker given up: %s", self.error)
                self.on, self.state, self.proc = False, "failed", None
                if self.on_give_up is not None:
                    try:
                        self.on_give_up()
                    except Exception:  # noqa: BLE001
                        log.exception("taking backtests back failed")
                return
            self.state = "down"
            log.warning("replay worker stopped (exit code %s); starting it again", code)
            try:
                self._spawn()
            except Exception as exc:  # noqa: BLE001
                self.error = f"could not start: {exc}"

    # -- talking to it

    def _http(self):
        import httpx

        if self._client is None:
            self._client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SEC, trust_env=False)
        return self._client

    async def call(self, method: str, path: str, *, params=None, content: bytes | None = None,
                   headers: dict | None = None, timeout: float | None = None) -> tuple[int, bytes]:
        """One request to the worker. Raises when it cannot be reached."""
        response = await self._http().request(
            method, f"http://127.0.0.1:{self.port}{path}", params=params, content=content,
            headers={**(headers or {}), HEADER: self._secret}, **({"timeout": timeout} if timeout else {}),
        )
        return response.status_code, response.content

    async def json(self, method: str, path: str, *, params=None, body=None, timeout: float | None = None):
        """(status, parsed JSON or None)."""
        content = json.dumps(body).encode() if body is not None else None
        headers = {"content-type": "application/json"} if body is not None else None
        status, raw = await self.call(method, path, params=params, content=content, headers=headers, timeout=timeout)
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    async def forward(self, request, path: str):
        """Pass a page request on and hand the worker's answer back unchanged."""
        from starlette.responses import JSONResponse, Response

        if self.state != "ready":
            text = STARTING_TEXT if self.state == "starting" else DOWN_TEXT
            return JSONResponse({"detail": text}, status_code=503, headers={"retry-after": "3"})
        body = await request.body()
        headers = {k: v for k, v in request.headers.items() if k.lower() in ("content-type", "accept")}
        try:
            response = await self._http().request(
                request.method, f"http://127.0.0.1:{self.port}{path}", params=list(request.query_params.multi_items()),
                content=body or None, headers={**headers, HEADER: self._secret},
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("replay worker did not answer %s %s: %s", request.method, path, exc)
            return JSONResponse({"detail": DOWN_TEXT}, status_code=503, headers={"retry-after": "3"})
        kept = {k: v for k, v in response.headers.items() if k.lower() in ("content-type", "content-disposition", "retry-after")}
        return Response(content=response.content, status_code=response.status_code, headers=kept)

    def snapshot(self) -> dict:
        force = forced()
        return {
            "on": self.on,
            "state": self.state,
            "saved": saved(),
            "forced": None if force is None else ("on" if force else "off"),
            "pid": self.proc.pid if self.alive() else None,
            "restarts": len(self.restarts),
            "error": self.error,
        }


manager = Manager()


def active() -> bool:
    """The desk hands backtests to the worker right now."""
    return manager.on


# ---------------------------------------------------------------------------------------------- the worker's side


async def watch_parent(poll: float = 2.0) -> None:
    """Worker: stop when the desk process is gone (never leave a backtest process behind)."""
    try:
        parent = int(os.environ.get(ENV_PARENT, "0") or 0)
    except ValueError:
        parent = 0
    if not parent:
        return
    while True:
        await asyncio.sleep(poll)
        if os.getppid() != parent:
            log.warning("the desk process is gone: the replay worker stops")
            os._exit(0)


# ---------------------------------------------------------------------------------------------- Groww pressure

PRESSURE_FILE = "groww_pressure.stamp"


def _pressure_path() -> Path:
    return _path().with_name(PRESSURE_FILE)


def note_pressure() -> None:
    """Desk: a bot's Groww call was refused for the rate limit. The worker's downloads wait on this stamp."""
    if not manager.on:
        return
    try:
        _pressure_path().write_text(str(time.time()))
    except OSError:
        pass


def pressure_age() -> float | None:
    """Worker: seconds since the desk's bots were last rate-limited, None when never (or long ago)."""
    try:
        return max(0.0, time.time() - _pressure_path().stat().st_mtime)
    except OSError:
        return None
