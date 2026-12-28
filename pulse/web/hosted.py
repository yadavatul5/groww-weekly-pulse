"""Read-only web app for hosting, enabled by `PULSE_READONLY=1`."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from pulse import state
from pulse.config import ConfigError, Settings, db_path, load_settings
from pulse.run import local_date, week_start
from pulse.store.db import MigrationError, session
from pulse.web import views

log = logging.getLogger("pulse.hosted")

REFRESH_SECONDS = 600
WORKERS = 2
CACHE_ENTRIES = 256
_REPO = re.compile(r"[\w.-]+/[\w.-]+")
_PRIVATE = ("recipient", "doc_url")

SECURITY_HEADERS = {
    "X-Robots-Tag": "noindex",
    "Strict-Transport-Security": "max-age=31536000",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


class HostedError(RuntimeError):
    pass


@dataclass(frozen=True)
class HostedConfig:
    repo: str
    port: int
    hosts: frozenset[str]


def enabled() -> bool:
    return os.environ.get("PULSE_READONLY", "").strip() == "1"


def _host(value: str) -> str | None:
    try:
        return urlsplit(f"//{value.strip()}").hostname
    except ValueError:
        return None


def load_config() -> HostedConfig:
    repo = os.environ.get("PULSE_GITHUB_REPO", "").strip()
    if not repo:
        raise HostedError("read-only mode needs PULSE_GITHUB_REPO")
    if not _REPO.fullmatch(repo):
        raise HostedError("PULSE_GITHUB_REPO must look like owner/repo")
    raw_port = os.environ.get("PORT", "").strip() or "10000"
    if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise HostedError("PORT must be a number from 1 to 65535")
    names = [
        os.environ.get("RENDER_EXTERNAL_HOSTNAME", ""),
        *os.environ.get("PULSE_ALLOWED_HOSTS", "").split(","),
    ]
    hosts = frozenset(h for h in map(_host, names) if h)
    if not hosts:
        raise HostedError("read-only mode needs RENDER_EXTERNAL_HOSTNAME or PULSE_ALLOWED_HOSTS")
    return HostedConfig(repo, int(raw_port), hosts)


class PublicStore:
    """Anonymous, read-only access to the state release of a public repository."""

    def __init__(self, repo: str, client: httpx.Client | None = None) -> None:
        self.repo = repo
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(60, connect=15),
            follow_redirects=True,
            headers={"User-Agent": "groww-weekly-pulse"},
        )

    def _get(self, url: str) -> httpx.Response:
        try:
            return self.client.get(url)
        except httpx.HTTPError as exc:
            raise state.StateError(f"GitHub request failed: {type(exc).__name__}") from exc

    def assets(self) -> list[str]:
        response = self._get(
            f"https://api.github.com/repos/{self.repo}/releases/tags/{state.RELEASE_TAG}"
        )
        if response.status_code in (403, 429):
            # Anonymous API calls share a small hourly limit per IP address.
            return self._assets_from_page()
        if response.status_code == 404:
            raise state.StateError(
                f"no public {state.RELEASE_TAG} release in {self.repo}; is the repository public?"
            )
        if response.status_code != 200:
            raise state.StateError(f"GitHub returned {response.status_code}")
        try:
            assets = response.json()["assets"]
            return [a["name"] for a in assets if a.get("state") == "uploaded"]
        except (ValueError, KeyError, TypeError) as exc:
            raise state.StateError("GitHub returned an unexpected release listing") from exc

    def _assets_from_page(self) -> list[str]:
        response = self._get(
            f"https://github.com/{self.repo}/releases/expanded_assets/{state.RELEASE_TAG}"
        )
        if response.status_code != 200:
            raise state.StateError(f"GitHub returned {response.status_code}")
        pattern = rf"/releases/download/{state.RELEASE_TAG}/([\w.-]+)"
        return sorted(set(re.findall(pattern, response.text)))

    def download(self, name: str, target: Path) -> None:
        url = f"https://github.com/{self.repo}/releases/download/{state.RELEASE_TAG}/{name}"
        try:
            with self.client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise state.StateError(f"GitHub returned {response.status_code} for {name}")
                with target.open("wb") as out:
                    for chunk in response.iter_bytes():
                        out.write(chunk)
        except httpx.HTTPError as exc:
            raise state.StateError(f"GitHub download failed: {type(exc).__name__}") from exc

    def upload(self, path: Path) -> None:
        raise state.StateError("the hosted app never writes to GitHub")

    def delete(self, name: str) -> None:
        raise state.StateError("the hosted app never writes to GitHub")


class ReadOnlyStore:
    """A store that can only list and download snapshots."""

    def __init__(self, store: state.Store) -> None:
        self._store = store

    def assets(self) -> list[str]:
        return self._store.assets()

    def download(self, name: str, target: Path) -> None:
        self._store.download(name, target)

    def upload(self, path: Path) -> None:
        raise state.StateError("the hosted app never writes to GitHub")

    def delete(self, name: str) -> None:
        raise state.StateError("the hosted app never writes to GitHub")


def _open_database(root: Path) -> None:
    path = db_path(root)
    if not path.is_file():
        raise state.StateError("no snapshot database is loaded")
    with session(path) as conn:
        conn.execute("SELECT count(*) FROM runs").fetchone()


def _public(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {k: None if k in _PRIVATE else _public(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_public(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[hidden]")
    return value


class _Gate:
    """Many concurrent readers, or one writer replacing the files."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._readers = 0
        self._writing = False

    @contextmanager
    def read(self) -> Iterator[None]:
        with self._cond:
            self._cond.wait_for(lambda: not self._writing)
            self._readers += 1
        try:
            yield
        finally:
            with self._cond:
                self._readers -= 1
                self._cond.notify_all()

    @contextmanager
    def write(self) -> Iterator[None]:
        with self._cond:
            self._writing = True
            self._cond.wait_for(lambda: self._readers == 0)
        try:
            yield
        finally:
            with self._cond:
                self._writing = False
                self._cond.notify_all()


class Snapshot:
    """The local copy of the shared state and the responses computed from it."""

    def __init__(
        self,
        settings: Settings,
        store: state.Store,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.root = settings.root
        self.store = ReadOnlyStore(store)
        self.clock = clock
        self.gate = _Gate()
        self._cache_lock = threading.Lock()
        self.name: str | None = None
        self.cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        self.checked = clock()
        self.refresher: threading.Thread | None = None
        self._guard = threading.Lock()
        self._secrets: tuple[str, ...] = ()
        self.on_load: Callable[[], None] | None = None

    def _prepare(self, staged: Path) -> None:
        _open_database(staged)

    @contextmanager
    def _swap(self) -> Iterator[None]:
        with self.gate.write():
            yield
            self.name = state.local_base(self.root)
            self.cache.clear()
            delivery = self.settings.pulse.delivery
            with session(db_path(self.root)) as conn:
                ids = {r[0] for r in conn.execute("SELECT doc_id FROM runs") if r[0]}
            values = {delivery.email_to, delivery.doc_id, *ids}
            self._secrets = tuple(v for v in values if v and len(v) >= 6)

    def load(self) -> str:
        name = state.pull(
            self.root, self.store, backup=False, prepare=self._prepare, swap=self._swap
        )
        self.checked = self.clock()
        log.info("Loaded snapshot %s", name)
        if self.on_load:
            self.on_load()
        return name

    def refresh(self) -> bool:
        """Load a newer snapshot if there is one, keeping the current copy on failure."""
        try:
            latest = state.latest(self.store)
            if latest is None or latest == self.name:
                return False
            self.load()
            return True
        except Exception as exc:  # a failed refresh must not take the app down
            log.error("Snapshot refresh failed; still serving %s: %s", self.name, exc)
            return False

    def maybe_refresh(self) -> None:
        with self._guard:
            now = self.clock()
            if now - self.checked < REFRESH_SECONDS:
                return
            if self.refresher is not None and self.refresher.is_alive():
                return
            self.checked = now
            self.refresher = threading.Thread(target=self.refresh, daemon=True)
            self.refresher.start()

    def healthy(self) -> bool:
        if self.name is None:
            return False
        try:
            with self.gate.read():
                _open_database(self.root)
        except (state.StateError, MigrationError, sqlite3.Error, OSError) as exc:
            log.error("Health check failed: %s", exc)
            return False
        return True

    def _key(self, path: str) -> tuple[str, str]:
        today = local_date(timezone=self.settings.pulse.window.timezone)
        return today.isoformat(), path

    def cached(self, path: str) -> bytes | None:
        return self.cache.get(self._key(path))

    def render(self, path: str, build: Callable[[Settings], Any]) -> bytes:
        with self.gate.read():
            key = self._key(path)
            body = self.cache.get(key)
            if body is None:
                body = bytes(JSONResponse(_public(build(self.settings), self._secrets)).body)
                with self._cache_lock:
                    self.cache[key] = body
                    while len(self.cache) > CACHE_ENTRIES:
                        self.cache.popitem(last=False)
            return body


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


class HostedGuard(BaseHTTPMiddleware):
    def __init__(self, app: Any, hosts: frozenset[str], snapshot: Snapshot) -> None:
        super().__init__(app)
        self.hosts = hosts
        self.snapshot = snapshot

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.url.path
        api = path == "/api" or path.startswith("/api/")
        if _host(request.headers.get("host", "")) not in self.hosts:
            response: Response = _error(403, "Unknown host.")
        elif api and request.method not in ("GET", "HEAD"):
            response = _error(404, "Unknown API endpoint.")
        else:
            if path != "/healthz":
                self.snapshot.maybe_refresh()
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if api or path == "/healthz":
            response.headers["Cache-Control"] = "no-store"
        return response


def create_hosted_app(snapshot: Snapshot, hosts: frozenset[str]) -> Starlette:
    dist = (snapshot.root / "frontend" / "dist").resolve()
    pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="pulse-read")

    @asynccontextmanager
    async def lifespan(app: Starlette):
        yield
        pool.shutdown(wait=False, cancel_futures=True)

    def key(fn: Callable[..., Any], args: list[str]) -> str:
        return repr((fn.__name__, *args))

    def read(fn: Callable[..., Any], *params: str) -> Callable:
        async def endpoint(request: Request) -> Response:
            args = [request.path_params[p] for p in params]
            if "run_id" in params:
                try:
                    week_start(request.path_params["run_id"])
                except ValueError as exc:
                    return _error(400, str(exc))
            path = key(fn, args)
            body = snapshot.cached(path)
            if body is None:
                loop = asyncio.get_running_loop()
                body = await loop.run_in_executor(
                    pool, snapshot.render, path, lambda s: fn(s, *args)
                )
            return Response(body, media_type="application/json")

        return endpoint

    def runs(settings: Settings) -> dict[str, Any]:
        return {**views.list_runs(settings), "read_only": True}

    def pipeline(settings: Settings, run_id: str) -> dict[str, Any]:
        return {**views.pipeline_view(settings, run_id), "job": None}

    async def healthz(request: Request) -> Response:
        if await asyncio.to_thread(snapshot.healthy):
            return PlainTextResponse("ok")
        return PlainTextResponse("unavailable", status_code=503)

    async def frontend(request: Request) -> Response:
        path = request.path_params.get("path", "")
        if path == "api" or path.startswith("api/"):
            return _error(404, "Unknown API endpoint.")
        index = dist / "index.html"
        if not index.is_file():
            return PlainTextResponse("The frontend is not available.", status_code=503)
        target = (dist / path).resolve()
        if path and target.is_relative_to(dist) and target.is_file():
            if path.startswith("assets/"):
                cache = {"Cache-Control": "public, max-age=31536000, immutable"}
                return FileResponse(target, headers=cache)
            return FileResponse(target)
        if path.startswith("assets/"):
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    async def not_found(request: Request, exc: Exception) -> Response:
        return _error(404, str(exc))

    async def config_error(request: Request, exc: Exception) -> Response:
        log.error("Config error: %s", exc)
        return _error(500, "The app is misconfigured.")

    routes = [
        Route("/healthz", healthz),
        Route("/api/runs", read(runs)),
        Route("/api/runs/{run_id}", read(views.run_detail, "run_id")),
        Route("/api/runs/{run_id}/themes", read(views.themes_view, "run_id")),
        Route(
            "/api/runs/{run_id}/themes/{theme_id}", read(views.theme_detail, "run_id", "theme_id")
        ),
        Route("/api/runs/{run_id}/trends", read(views.trends, "run_id")),
        Route("/api/runs/{run_id}/pipeline", read(pipeline, "run_id")),
        Route("/api/settings", read(views.settings_view)),
        Route("/{path:path}", frontend),
    ]
    app = Starlette(
        routes=routes,
        middleware=[Middleware(HostedGuard, hosts=hosts, snapshot=snapshot)],
        exception_handlers={views.NotFound: not_found, ConfigError: config_error},
        lifespan=lifespan,
    )
    def warm() -> None:
        """Compute the latest week's pages ahead of the first visitor."""
        try:
            listed = snapshot.render(key(runs, []), runs)
            stored = json.loads(listed)["runs"]
            if not stored:
                return
            rid = stored[0]["run_id"]
            snapshot.render(key(views.settings_view, []), views.settings_view)
            for fn in (views.run_detail, views.themes_view, views.trends, pipeline):
                body = snapshot.render(key(fn, [rid]), lambda s, fn=fn: fn(s, rid))
                if fn is views.themes_view:
                    themes = [t["id"] for t in json.loads(body)["themes"]]
            for theme in themes:
                snapshot.render(
                    key(views.theme_detail, [rid, theme]),
                    lambda s, theme=theme: views.theme_detail(s, rid, theme),
                )
        except Exception as exc:  # warming is only an optimisation
            log.warning("Cache warm-up failed: %s", exc)

    def schedule_warm() -> None:
        pool.submit(warm)

    app.state.snapshot = snapshot
    app.state.warm = schedule_warm
    return app


def build(root: Path) -> tuple[HostedConfig, Starlette]:
    """Validate the environment and load the latest snapshot before serving."""
    config = load_config()
    if (root / ".git").exists():
        raise HostedError("read-only mode would overwrite this checkout's local data")
    if not (root / state.WORKFLOW).is_file():
        raise HostedError(f"{state.WORKFLOW} is missing")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    snapshot = Snapshot(load_settings(root), PublicStore(config.repo))
    snapshot.load()
    app = create_hosted_app(snapshot, config.hosts)
    snapshot.on_load = app.state.warm
    app.state.warm()
    return config, app
