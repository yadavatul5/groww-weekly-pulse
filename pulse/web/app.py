"""Starlette application behind `pulse serve`."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from pulse.config import ConfigError, PulseConfig, Settings, load_settings
from pulse.process.pii import mask_pii
from pulse.run import local_date, week_start, window
from pulse.web import views
from pulse.web.jobs import STAGES, Busy, JobRunner

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CLIENT_HEADER = "x-pulse-client"
MAX_UPLOAD = 20 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


class LocalOnly(BaseHTTPMiddleware):
    """Accept only local hosts, and only same-app writes."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        host = urlsplit(f"//{request.headers.get('host', '')}").hostname
        if host not in LOCAL_HOSTS:
            return _error(403, "This server only accepts local requests.")
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
                return _error(403, "Cross-origin requests are not allowed.")
            if request.headers.get(CLIENT_HEADER) != "1":
                return _error(403, "Missing client header.")
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response


async def _json(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise ApiError(400, "Expected a JSON body.") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "Expected a JSON object.")
    return data


def _run_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ApiError(400, "A run ID is required.")
    try:
        week_start(value)
    except ValueError as exc:
        raise ApiError(400, str(exc)) from exc
    return value


def save_weeks(root: Path, weeks: int) -> None:
    """Update `window.weeks` in place so the rest of the YAML file is untouched."""
    path = root / "config" / "pulse.yaml"
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    section = data.get("window")
    if isinstance(section, dict) and "weeks" in section:
        pattern = re.compile(r"(?ms)(^window:[^\n]*\n(?:[ \t#][^\n]*\n|\n)*?[ \t]+weeks:[ \t]*)\d+")
        updated, count = pattern.subn(lambda m: f"{m.group(1)}{weeks}", text, count=1)
    elif isinstance(section, dict):
        updated, count = re.subn(
            r"(?m)^(window:[^\n]*\n)", rf"\g<1>  weeks: {weeks}\n", text, count=1
        )
    else:
        updated, count = f"{text.rstrip()}\n\nwindow:\n  weeks: {weeks}\n", 1
    if not count:
        raise ApiError(409, "Could not update window.weeks in config/pulse.yaml.")
    config = PulseConfig.model_validate(yaml.safe_load(updated))
    if config.window.weeks != weeks:
        raise ApiError(409, "Could not update window.weeks in config/pulse.yaml.")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, path)


def import_reviews(settings: Settings, suffix: str, content: bytes) -> dict[str, Any]:
    """Ingest an uploaded export from a temporary file that is deleted afterwards."""
    from pulse.ingest.file_import import FileImportSource
    from pulse.ingest.pipeline import ingest

    cfg = settings.pulse
    span = window(local_date(timezone=cfg.window.timezone), cfg.window.weeks)
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / f"upload{suffix}").write_bytes(content)
        source = FileImportSource(
            settings.root,
            cfg.ingest.file_import.model_copy(update={"directory": directory}),
            cfg.window.timezone,
        )
        report = ingest(settings, span, [source])
    result = report.sources[source.name]
    if report.failed:
        raise ApiError(400, result.error or "The file could not be imported.")
    return {
        "fetched": report.fetched,
        "inserted": report.stored.inserted,
        "updated": report.stored.updated,
        "unchanged": report.stored.unchanged,
        "duplicates": report.processed.duplicates + report.stored.duplicates,
        "too_short": report.processed.too_short,
        "other_language": report.processed.other_language,
        "skipped": result.skipped,
    }


def local_health(root: Path) -> list[dict[str, Any]]:
    from pulse.doctor import _check_config, _check_database, _check_llm

    config, settings = _check_config(root)
    checks = [config, _check_database(root), _check_llm(root, settings)]
    return [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in checks]


def delivery_health(settings: Settings) -> dict[str, Any]:
    from pulse.doctor import _check_delivery, check_mcp

    check = _check_delivery(settings)
    if check.ok:
        check = check_mcp(settings)
    return {"name": "delivery", "ok": check.ok, "detail": check.detail}


def create_app(root: Path, runner: JobRunner | None = None) -> Starlette:
    runner = runner or JobRunner(root)
    dist = (root / "frontend" / "dist").resolve()

    def settings() -> Settings:
        return load_settings(root)

    @contextmanager
    def exclusive() -> Iterator[None]:
        if not runner.lock.acquire(blocking=False):
            raise Busy("Another pipeline operation is already running.")
        try:
            yield
        finally:
            runner.lock.release()

    async def call(fn: Callable[..., Any], *args: Any) -> Any:
        return await run_in_threadpool(fn, *args)

    def read(fn: Callable[..., Any], *params: str) -> Callable:
        async def endpoint(request: Request) -> Response:
            args = [
                _run_id(request.path_params[p]) if p == "run_id" else request.path_params[p]
                for p in params
            ]
            return JSONResponse(await call(lambda: fn(settings(), *args)))

        return endpoint

    async def pipeline(request: Request) -> Response:
        rid = _run_id(request.path_params["run_id"])
        view = await call(lambda: views.pipeline_view(settings(), rid))
        return JSONResponse({**view, "job": runner.snapshot()})

    async def start_job(request: Request) -> Response:
        body = await _json(request)
        mode = body.get("mode")
        cfg = await call(settings)
        if mode == "run":
            rid = views.current_run_id(cfg)
            view = await call(views.pipeline_view, cfg, rid)
            delivery = view["delivery"]
            if delivery and (delivery["doc"] != "pending" or delivery["email"] != "pending"):
                raise ApiError(409, f"{rid} has already been delivered and cannot be re-run.")
            stages = list(STAGES)
        elif mode == "resume":
            rid = _run_id(body.get("run_id"))
            view = await call(views.pipeline_view, cfg, rid)
            stage = view["next_stage"]
            if stage is None:
                raise ApiError(409, f"{rid} is already complete.")
            if stage == "deliver":
                raise ApiError(409, f"{rid} only needs delivery. Use Deliver pulse to send it.")
            stages = list(STAGES[STAGES.index(stage) :])
        else:
            raise ApiError(400, "mode must be 'run' or 'resume'.")
        return JSONResponse(runner.start(rid, stages), status_code=202)

    async def job(request: Request) -> Response:
        return JSONResponse({"job": runner.snapshot()})

    async def deliver(request: Request) -> Response:
        from pulse.deliver.deliver import DeliveryError
        from pulse.deliver.deliver import deliver as run_deliver

        rid = _run_id(request.path_params["run_id"])

        def work() -> dict[str, Any]:
            with exclusive():
                try:
                    result = run_deliver(settings(), rid)
                except DeliveryError as exc:
                    raise ApiError(409, mask_pii(str(exc))) from exc
            return {
                "delivered": result.delivered,
                "agent_request": result.request_path is not None,
            }

        return JSONResponse(await call(work))

    async def resolve(request: Request) -> Response:
        from pulse.deliver.deliver import DeliveryError
        from pulse.deliver.deliver import resolve as run_resolve

        rid = _run_id(request.path_params["run_id"])
        choice = (await _json(request)).get("resolution")
        if choice not in ("done", "retry", "doc-only"):
            raise ApiError(400, "resolution must be done, retry, or doc-only.")

        def work() -> dict[str, Any]:
            with exclusive():
                try:
                    state = run_resolve(settings(), rid, choice)
                except DeliveryError as exc:
                    raise ApiError(409, mask_pii(str(exc))) from exc
            return {"status": state.status}

        return JSONResponse(await call(work))

    async def dry_run(request: Request) -> Response:
        from pulse.deliver.adapters import AdapterError
        from pulse.deliver.deliver import DeliveryError
        from pulse.deliver.deliver import deliver as run_deliver

        rid = _run_id(request.path_params["run_id"])

        def work() -> dict[str, Any]:
            cfg = settings()
            view = views.pipeline_view(cfg, rid)
            remaining = [s for s, v in view["stages"].items() if v != "done"]
            out: dict[str, Any] = {
                "run_id": rid,
                "remaining": remaining,
                "calls": [],
                "skipped": [],
                "error": None,
            }
            if view["stages"]["compose"] != "done":
                return out
            try:
                result = run_deliver(cfg, rid, dry_run=True)
            except (DeliveryError, AdapterError) as exc:
                out["error"] = mask_pii(str(exc))
                return out
            out["calls"] = [c.as_dict() for c in result.calls]
            out["skipped"] = result.skipped
            return out

        return JSONResponse(await call(work))

    async def health(request: Request) -> Response:
        return JSONResponse({"checks": await call(local_health, root)})

    async def update_settings(request: Request) -> Response:
        weeks = (await _json(request)).get("weeks")
        if isinstance(weeks, bool) or not isinstance(weeks, int) or not 8 <= weeks <= 12:
            raise ApiError(400, "weeks must be a whole number from 8 to 12.")

        def work() -> dict[str, Any]:
            with exclusive():
                save_weeks(root, weeks)
            return views.settings_view(settings())

        return JSONResponse(await call(work))

    async def sync_state(request: Request) -> Response:
        from pulse import state

        def work() -> dict[str, Any]:
            with exclusive():
                try:
                    return {"snapshot": state.pull(root, state.open_store(root))}
                except state.StateError as exc:
                    raise ApiError(409, str(exc)) from exc

        return JSONResponse(await call(work))

    async def upload(request: Request) -> Response:
        suffix = Path(request.query_params.get("filename", "")).suffix.lower()
        if suffix not in (".csv", ".json", ".jsonl"):
            raise ApiError(400, "Upload a .csv, .json, or .jsonl file.")
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > MAX_UPLOAD:
                raise ApiError(413, "The file is larger than 20 MB.")
        if not content:
            raise ApiError(400, "The file is empty.")

        def work() -> dict[str, Any]:
            with exclusive():
                return import_reviews(settings(), suffix, bytes(content))

        return JSONResponse(await call(work))

    async def frontend(request: Request) -> Response:
        path = request.path_params.get("path", "")
        if path == "api" or path.startswith("api/"):
            return _error(404, "Unknown API endpoint.")
        index = dist / "index.html"
        if not index.is_file():
            return PlainTextResponse(
                "The frontend has not been built. Run `npm install && npm run build` in frontend/.",
                status_code=503,
            )
        target = (dist / path).resolve()
        if path and target.is_relative_to(dist) and target.is_file():
            return FileResponse(target)
        if path.startswith("assets/"):
            return PlainTextResponse("Not found", status_code=404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    async def api_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return _error(exc.status, exc.message)

    async def not_found(request: Request, exc: Exception) -> Response:
        return _error(404, str(exc))

    async def busy(request: Request, exc: Exception) -> Response:
        return _error(409, str(exc))

    async def config_error(request: Request, exc: Exception) -> Response:
        return _error(500, str(exc))

    routes = [
        Route("/api/runs", read(views.list_runs)),
        Route("/api/runs/{run_id}", read(views.run_detail, "run_id")),
        Route("/api/runs/{run_id}/themes", read(views.themes_view, "run_id")),
        Route(
            "/api/runs/{run_id}/themes/{theme_id}", read(views.theme_detail, "run_id", "theme_id")
        ),
        Route("/api/runs/{run_id}/trends", read(views.trends, "run_id")),
        Route("/api/runs/{run_id}/pipeline", pipeline),
        Route("/api/runs/{run_id}/dry-run", dry_run),
        Route("/api/runs/{run_id}/deliver", deliver, methods=["POST"]),
        Route("/api/runs/{run_id}/resolve", resolve, methods=["POST"]),
        Route("/api/jobs", job),
        Route("/api/jobs", start_job, methods=["POST"]),
        Route("/api/health", health),
        Route("/api/health/delivery", read(delivery_health)),
        Route("/api/settings", read(views.settings_view)),
        Route("/api/settings", update_settings, methods=["PUT"]),
        Route("/api/import", upload, methods=["POST"]),
        Route("/api/state/pull", sync_state, methods=["POST"]),
        Route("/{path:path}", frontend),
    ]
    app = Starlette(
        routes=routes,
        middleware=[Middleware(LocalOnly)],
        exception_handlers={
            ApiError: api_error,
            views.NotFound: not_found,
            Busy: busy,
            ConfigError: config_error,
        },
    )
    app.state.runner = runner
    return app
